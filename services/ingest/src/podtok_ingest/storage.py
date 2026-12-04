"""Object storage for generated audio (S3 API; SeaweedFS locally, any S3 in production).

Objects are written once and never changed, so their public URLs can be cached forever.
"""

from typing import Protocol


class StorageError(Exception):
    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


class ObjectStore(Protocol):
    def head(self, key: str) -> dict[str, str] | None:
        """The object's user metadata, or None if it doesn't exist."""
        ...

    def put(self, key: str, data: bytes, content_type: str, metadata: dict[str, str]) -> None: ...

    def url(self, key: str) -> str: ...


class S3Store:
    def __init__(self, client, bucket: str, public_base_url: str):
        self.client = client
        self.bucket = bucket
        self.public_base_url = public_base_url.rstrip("/")

    @classmethod
    def from_settings(cls, settings) -> "S3Store":
        import boto3
        from botocore.config import Config

        client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key,
            region_name="us-east-1",
            config=Config(retries={"max_attempts": 3, "mode": "standard"}),
        )
        return cls(client, settings.s3_bucket_audio, settings.s3_public_base_url)

    def head(self, key: str) -> dict[str, str] | None:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise StorageError(f"S3 head {key}: {exc}") from exc
        except BotoCoreError as exc:
            raise StorageError(f"S3 head {key}: {exc}") from exc
        return response.get("Metadata", {})

    def put(self, key: str, data: bytes, content_type: str, metadata: dict[str, str]) -> None:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
                CacheControl="public, max-age=31536000, immutable",
                Metadata=metadata,
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(f"S3 put {key}: {exc}") from exc

    def url(self, key: str) -> str:
        return f"{self.public_base_url}/{key}"


class MemoryStore:
    """In-memory store for tests."""

    def __init__(self, base_url: str = "http://storage.test/bucket"):
        self.objects: dict[str, tuple[bytes, str, dict[str, str]]] = {}
        self.base_url = base_url

    def head(self, key: str) -> dict[str, str] | None:
        obj = self.objects.get(key)
        return dict(obj[2]) if obj else None

    def put(self, key: str, data: bytes, content_type: str, metadata: dict[str, str]) -> None:
        self.objects[key] = (data, content_type, dict(metadata))

    def url(self, key: str) -> str:
        return f"{self.base_url}/{key}"
