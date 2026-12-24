import base64
import io
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.base import Base
from app.domains.activity.models import ActivityEvent
from app.domains.artifacts import routes
from app.domains.artifacts.storage import FileObjectStore, S3ObjectStore
from app.domains.bridges.auth import hash_credential
from app.domains.bridges.models import Bridge
from app.domains.discussions.models import Decision, DiscussionMessage, DiscussionThread
from app.domains.identity.models import Project, ProjectMembership, Team, TeamMembership, User

assert {Decision.__tablename__, DiscussionMessage.__tablename__, DiscussionThread.__tablename__}


class MemoryStore:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    async def put(self, object_key: str, content: bytes) -> None:
        self.objects[object_key] = content

    async def get(self, object_key: str) -> bytes:
        if object_key not in self.objects:
            raise FileNotFoundError(object_key)
        return self.objects[object_key]

    async def delete(self, object_key: str) -> None:
        self.objects.pop(object_key, None)


class FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.last_put: dict = {}

    def put_object(self, **kwargs):
        self.last_put = kwargs
        self.objects[kwargs["Key"]] = kwargs["Body"]

    def get_object(self, **kwargs):
        return {"Body": io.BytesIO(self.objects[kwargs["Key"]])}

    def delete_object(self, **kwargs):
        self.objects.pop(kwargs["Key"], None)


@pytest.mark.asyncio
async def test_private_stores_keep_generated_keys_and_no_public_acl(tmp_path, monkeypatch):
    local = FileObjectStore(tmp_path / "private")
    object_key = uuid4().hex
    await local.put(object_key, b"local artifact")
    assert await local.get(object_key) == b"local artifact"
    assert local._path(object_key).stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError):
        local._path("../outside")

    fake = FakeS3()
    import boto3

    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: fake)
    remote = S3ObjectStore("private-test-bucket", "us-east-1", "http://s3.test")
    await remote.put(object_key, b"remote artifact")
    assert await remote.get(object_key) == b"remote artifact"
    assert "ACL" not in fake.last_put
    assert fake.last_put["ServerSideEncryption"] == "AES256"
    await remote.delete(object_key)
    assert not fake.objects

    supabase = S3ObjectStore(
        "private-test-bucket",
        "us-east-1",
        "https://project.storage.supabase.co/storage/v1/s3",
        server_side_encryption=None,
    )
    await supabase.put(object_key, b"supabase artifact")
    assert "ServerSideEncryption" not in fake.last_put


@pytest.mark.asyncio
async def test_transcripts_require_explicit_link_and_reads_require_membership(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    store = MemoryStore()
    monkeypatch.setattr(routes, "get_object_store", lambda: store)

    async with factory() as session:
        owner, outsider, team = (
            User(issuer="https://id.example", subject="artifact-owner"),
            User(issuer="https://id.example", subject="artifact-outsider"),
            Team(name="Artifacts"),
        )
        session.add_all([owner, outsider, team])
        await session.flush()
        project = Project(name="Private project", team_id=team.id)
        session.add(project)
        await session.flush()
        session.add_all(
            [
                TeamMembership(team_id=team.id, user_id=owner.id),
                ProjectMembership(project_id=project.id, user_id=owner.id),
            ]
        )
        credential = "bridge-secret-for-tests"
        bridge = Bridge(
            project_id=project.id,
            member_id=owner.id,
            name="Owner VS Code",
            credential_hash=hash_credential(credential),
            protocol_version="1",
        )
        session.add(bridge)
        await session.commit()
        auth = f"Bearer {credential}"
        session_key = "codex-thread-123"
        content = b"User prompt and assistant progress update"
        request = routes.ArtifactUpload(
            eventId=uuid4(),
            artifactType="transcript",
            contentBase64=base64.b64encode(content).decode(),
            sessionId=session_key,
        )

        with pytest.raises(HTTPException) as unlinked:
            await routes.upload_artifact(bridge.id, request, session, auth)
        assert unlinked.value.status_code == 403

        link = await routes.link_session(
            bridge.id, routes.SessionLinkRequest(sessionId=session_key), session, auth
        )
        await routes.link_session(
            bridge.id, routes.SessionLinkRequest(sessionId=session_key), session, auth
        )
        link_events = await session.scalars(
            select(ActivityEvent).where(
                ActivityEvent.project_id == project.id,
                ActivityEvent.event_type == "agent.session_linked",
            )
        )
        assert len(list(link_events)) == 1
        uploaded = await routes.upload_artifact(bridge.id, request, session, auth)
        duplicate = await routes.upload_artifact(bridge.id, request, session, auth)
        assert uploaded.id and uploaded.byteSize == len(content)
        assert duplicate.duplicate is True and duplicate.id == uploaded.id
        assert link.sessionId == session_key and len(store.objects) == 1

        response = await routes.read_artifact(uploaded.id, owner, session)
        assert response.body == content
        assert response.headers["cache-control"] == "private, no-store"

        with pytest.raises(HTTPException) as denied:
            await routes.read_artifact(uploaded.id, outsider, session)
        assert denied.value.status_code == 403

        await routes.unlink_session(
            bridge.id, routes.SessionUnlinkRequest(sessionId=session_key), session, auth
        )
        await routes.unlink_session(
            bridge.id, routes.SessionUnlinkRequest(sessionId=session_key), session, auth
        )
        unlink_events = await session.scalars(
            select(ActivityEvent).where(
                ActivityEvent.project_id == project.id,
                ActivityEvent.event_type == "agent.session_unlinked",
            )
        )
        assert len(list(unlink_events)) == 1
        with pytest.raises(HTTPException) as unlinked_retry:
            await routes.upload_artifact(
                bridge.id,
                request.model_copy(update={"eventId": uuid4()}),
                session,
                auth,
            )
        assert unlinked_retry.value.status_code == 403
    await engine.dispose()
