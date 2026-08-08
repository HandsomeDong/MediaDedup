"""Version constants shared by desktop, API and health checks."""

SERVER_VERSION = "0.2.0"
SCHEMA_VERSION = 14
IMAGE_FEATURE_VERSION = 2
VIDEO_FEATURE_VERSION = 2


def feature_version_text() -> str:
    return f"image:{IMAGE_FEATURE_VERSION},video:{VIDEO_FEATURE_VERSION}"
