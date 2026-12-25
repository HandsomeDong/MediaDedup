"""Public Windows download metadata, independent of the server and database versions."""

SOURCE_VERSION = "0.2.1"
ASSET_NAME = "MediaDedupClient-Windows-x64.zip"
REPOSITORY = "HandsomeDong/MediaDedup"


def windows_download_info() -> dict[str, str]:
    releases = f"https://github.com/{REPOSITORY}/releases"
    return {
        "version": SOURCE_VERSION,
        "architecture": "x64",
        "asset_name": ASSET_NAME,
        "download_url": f"{releases}/latest/download/{ASSET_NAME}",
        "release_url": releases,
        "check_url": f"https://api.github.com/repos/{REPOSITORY}/releases/latest",
    }
