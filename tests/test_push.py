"""Web Push tests: encryption, payload, delivery log and failure handling."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from app.db import create_db_engine, create_tables
from app.models import (
    AdminUser,
    AlertDelivery,
    BackupJob,
    BackupRun,
    PushSubscription,
    Server,
)
from app.services.alerts import AlertEvent, event_from_run
from app.services.push import (
    MAX_FAILURES,
    PushConfig,
    PushGone,
    active_subscriptions,
    b64u_encode,
    deliver_push,
    encrypt_payload,
    generate_vapid_keys,
    push_payload,
    send_push,
    set_runtime_push,
    subscribe,
    unsubscribe,
)
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlmodel import Session, select


def make_engine(tmp_path: Path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'push.db'}")
    create_tables(engine)
    return engine


def client_keys() -> tuple[ec.EllipticCurvePrivateKey, bytes, str]:
    """Return a browser-like subscription key pair and its two strings."""
    private = ec.generate_private_key(ec.SECP256R1())
    public = private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    auth = b"0123456789abcdef"
    return private, public, auth.decode()


def decrypt(body: bytes, private: ec.EllipticCurvePrivateKey, public: bytes, auth: bytes) -> bytes:
    """Decrypt an aes128gcm push body, as a browser would."""
    salt = body[:16]
    id_length = body[20]
    key_id = body[21 : 21 + id_length]
    ciphertext = body[21 + id_length :]
    ephemeral = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), key_id)
    shared = private.exchange(ec.ECDH(), ephemeral)
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth,
        info=b"WebPush: info\x00" + public + key_id,
    ).derive(shared)
    content_key = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(ikm)
    return AESGCM(content_key).decrypt(nonce, ciphertext, None)


def test_encrypt_payload_round_trip() -> None:
    private, public, auth = client_keys()
    payload = b'{"text":"backup failed"}'
    body = encrypt_payload(b64u_encode(public), b64u_encode(auth.encode()), payload)
    plain = decrypt(body, private, public, auth.encode())
    assert plain == payload + b"\x02"


def test_vapid_payload_and_headers() -> None:
    public, private = generate_vapid_keys()
    config = PushConfig(public_key=public, private_key=private)
    assert config.private.public_key().public_numbers().x.bit_length() > 200

    headers = {}
    body_sent = {}

    def fake_sender(endpoint: str, body: bytes, headers_in: dict[str, str]) -> int:
        headers.update(headers_in)
        body_sent.update({"endpoint": endpoint, "body": body})
        return 201

    subscription = PushSubscription(
        user_id=1,
        endpoint="https://push.example.com/send/1",
        p256dh=b64u_encode(client_keys()[1]),
        auth=b64u_encode(b"0123456789abcdef"),
    )
    status = send_push(subscription, b'{"kind":"test"}', config, sender=fake_sender)
    assert status == 201
    assert headers["Authorization"].startswith("vapid t=")
    assert f"k={public}" in headers["Authorization"]
    assert headers["Content-Encoding"] == "aes128gcm"
    assert headers["TTL"]
    assert isinstance(body_sent["body"], bytes)


def build_run(tmp_path: Path) -> tuple[Session, BackupRun, BackupJob]:
    engine = make_engine(tmp_path)
    session = Session(engine)
    session.add(AdminUser(username="operator", password_hash="x"))
    session.add(
        Server(
            id=1,
            name="pg-main",
            engine="postgresql",
            version="16",
            host="127.0.0.1",
            port=5432,
            database="appdb",
        )
    )
    session.commit()
    job = BackupJob(
        id=1,
        name="nightly-appdb",
        server_id=1,
        schedule_cron="0 2 * * *",
        storage_target="./backups",
    )
    session.add(job)
    run = BackupRun(
        id=1,
        job_id=1,
        status="failed",
        error="pg_dump exited with code 1",
        started_at=datetime.now(UTC),
        finished_at=datetime.now(UTC),
    )
    session.add(run)
    session.commit()
    return session, run, job


def test_push_payload_names_the_job_and_reason(tmp_path: Path) -> None:
    session, run, job = build_run(tmp_path)
    event = event_from_run(
        "backup_failed", run, job, run.error or "the run did not finish"
    )
    body = json.loads(push_payload(event))
    assert body["job"] == "nightly-appdb"
    assert body["kind"] == "backup_failed"
    assert "pg_dump exited with code 1" in body["text"]
    assert "nightly-appdb" in body["text"]
    assert body["time"]


def test_deliver_push_logs_each_send(tmp_path: Path) -> None:
    public, private = generate_vapid_keys()
    set_runtime_push(PushConfig(public_key=public, private_key=private))
    session, run, job = build_run(tmp_path)
    _, public_key, auth = client_keys()
    subscribe(
        session,
        user_id=1,
        device="Pixel",
        endpoint="https://push.example.com/send/1",
        p256dh=b64u_encode(public_key),
        auth=b64u_encode(auth.encode()),
    )
    event = event_from_run("backup_failed", run, job, "pg_dump exited with code 1")
    sent = deliver_push(session, event, sender=lambda *args: 201)
    assert sent == 1

    rows = session.exec(select(AlertDelivery)).all()
    assert [(row.channel, row.status) for row in rows] == [("push", "sent")]
    assert rows[0].kind == "backup_failed"
    assert rows[0].run_id == 1

    # A second delivery of the same event is not sent twice.
    assert deliver_push(session, event, sender=lambda *args: 201) == 0
    set_runtime_push(None)


def test_subscription_disabled_after_three_failures(tmp_path: Path) -> None:
    public, private = generate_vapid_keys()
    set_runtime_push(PushConfig(public_key=public, private_key=private))
    session, run, job = build_run(tmp_path)
    _, public_key, auth = client_keys()
    row = subscribe(
        session,
        user_id=1,
        device="Pixel",
        endpoint="https://push.example.com/send/1",
        p256dh=b64u_encode(public_key),
        auth=b64u_encode(auth.encode()),
    )

    def always_fail(*args) -> int:
        raise RuntimeError("push service refused the message")

    event = event_from_run("backup_failed", run, job, "boom")
    for _ in range(MAX_FAILURES):
        deliver_push(session, event, sender=always_fail)

    session.refresh(row)
    assert row.failures == MAX_FAILURES
    assert row.disabled is True
    assert active_subscriptions(session) == []

    failures = session.exec(
        select(AlertDelivery).where(AlertDelivery.status == "failed")
    ).all()
    assert len(failures) == MAX_FAILURES
    set_runtime_push(None)


def test_gone_endpoint_is_disabled_at_once(tmp_path: Path) -> None:
    public, private = generate_vapid_keys()
    set_runtime_push(PushConfig(public_key=public, private_key=private))
    session, run, job = build_run(tmp_path)
    _, public_key, auth = client_keys()
    row = subscribe(
        session,
        user_id=1,
        device="Pixel",
        endpoint="https://push.example.com/send/gone",
        p256dh=b64u_encode(public_key),
        auth=b64u_encode(auth.encode()),
    )

    def gone(*args) -> int:
        raise PushGone("HTTP 410")

    deliver_push(session, event_from_run("backup_failed", run, job, "boom"), sender=gone)
    session.refresh(row)
    assert row.disabled is True
    set_runtime_push(None)


def test_unsubscribe_removes_the_row(tmp_path: Path) -> None:
    session, _, _ = build_run(tmp_path)
    _, public_key, auth = client_keys()
    subscribe(
        session,
        user_id=1,
        device="Pixel",
        endpoint="https://push.example.com/send/1",
        p256dh=b64u_encode(public_key),
        auth=b64u_encode(auth.encode()),
    )
    assert unsubscribe(session, "https://push.example.com/send/1") is True
    assert session.exec(select(PushSubscription)).first() is None


def test_event_time_is_utc() -> None:
    moment = datetime(2026, 12, 11, 9, 30, tzinfo=UTC)
    event = AlertEvent(
        kind="backup_failed",
        run_id=1,
        job_name="nightly",
        status="failed",
        detail="boom",
        occurred_at=moment,
    )
    assert json.loads(push_payload(event))["time"] == "2026-12-11T09:30:00+00:00"
