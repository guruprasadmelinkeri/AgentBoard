import asyncio
import os
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

from app.core.config import get_settings


class ObjectStore(Protocol):
    async def put(self, object_key: str, content: bytes) -> None: ...

    async def get(self, object_key: str) -> bytes: ...

    async def delete(self, object_key: str) -> None: ...


class S3ObjectStore:
    """Private S3-compatible store; the API remains the authorization gateway."""

    def __init__(
        self,
        bucket: str,
        region: str | None,
        endpoint_url: str | None,
        server_side_encryption: str | None = "AES256",
    ):
        import boto3

        self.bucket = bucket
        self.client = boto3.client("s3", region_name=region, endpoint_url=endpoint_url)
        self.server_side_encryption = server_side_encryption or None

    @staticmethod
    def _key(object_key: str) -> str:
        try:
            return f"{UUID(hex=object_key).hex}.blob"
        except (ValueError, AttributeError) as exc:
            raise ValueError("Invalid object key") from exc

    async def put(self, object_key: str, content: bytes) -> None:
        request = {
            "Bucket": self.bucket,
            "Key": self._key(object_key),
            "Body": content,
            "ContentType": "application/octet-stream",
        }
        if self.server_side_encryption:
            request["ServerSideEncryption"] = self.server_side_encryption
        await asyncio.to_thread(self.client.put_object, **request)

    async def get(self, object_key: str) -> bytes:
        def read() -> bytes:
            response = self.client.get_object(Bucket=self.bucket, Key=self._key(object_key))
            return response["Body"].read()

        return await asyncio.to_thread(read)

    async def delete(self, object_key: str) -> None:
        await asyncio.to_thread(
            self.client.delete_object, Bucket=self.bucket, Key=self._key(object_key)
        )


class FileObjectStore:
    """Private local development store using generated UUID keys only."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)

    def _path(self, object_key: str) -> Path:
        try:
            safe_key = f"{UUID(hex=object_key).hex}.blob"
        except (ValueError, AttributeError) as exc:
            raise ValueError("Invalid object key") from exc
        path = (self.root / safe_key).resolve()
        if path.parent != self.root:
            raise ValueError("Object path escapes storage root")
        return path

    async def put(self, object_key: str, content: bytes) -> None:
        path = self._path(object_key)
        temporary = path.with_suffix(f".{uuid4().hex}.tmp")
        try:
            with temporary.open("xb") as stream:
                os.chmod(temporary, 0o600)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
            os.chmod(path, 0o600)
        finally:
            temporary.unlink(missing_ok=True)

    async def get(self, object_key: str) -> bytes:
        return self._path(object_key).read_bytes()

    async def delete(self, object_key: str) -> None:
        self._path(object_key).unlink(missing_ok=True)


_store: ObjectStore | None = None


def get_object_store() -> ObjectStore:
    global _store
    if _store is None:
        settings = get_settings()
        bucket = settings.artifact_bucket
        if bucket:
            _store = S3ObjectStore(
                bucket=bucket,
                region=settings.artifact_region,
                endpoint_url=settings.artifact_endpoint,
                server_side_encryption=settings.artifact_server_side_encryption,
            )
        else:
            _store = FileObjectStore(settings.artifact_dir)
    return _store
