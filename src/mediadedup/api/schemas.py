from __future__ import annotations

from pydantic import BaseModel, Field

from mediadedup.services.upload_checks import MAX_FILES


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    path: str = Field(min_length=1)


class ProjectRename(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class ProjectRelocate(BaseModel):
    path: str = Field(min_length=1)


class DataRootRequest(BaseModel):
    path: str = Field(min_length=1)


class PathsRequest(BaseModel):
    paths: list[str] = Field(min_length=1)
    confirm_permanent: bool = False


class ProjectRecycleRequest(PathsRequest):
    expected_versions: list[str] | None = None


class UploadCheckRequest(BaseModel):
    project_id: int | None = Field(default=None, gt=0)
    compare_within: bool = True
    file_count: int = Field(ge=1, le=MAX_FILES)


class IdsRequest(BaseModel):
    ids: list[int] = Field(min_length=1)


class DuplicateScopeRequest(BaseModel):
    scope_type: str = Field(pattern="^(project|batch)$")
    scope_id: int = Field(gt=0)


class FolderGroupSelectionRequest(DuplicateScopeRequest):
    group_keys: list[str] = Field(min_length=1)
    media_type: str = Field(default="all", pattern="^(all|image|video)$")


class ExclusionsRequest(BaseModel):
    paths: list[str] = Field(min_length=1)
    path_type: str = Field(pattern="^(file|folder)$")


class MatchActionRequest(BaseModel):
    match_ids: list[int] = Field(min_length=1)
    side: str | None = Field(default=None, pattern="^[ABab]$")
    confirm_permanent: bool = False


class PermanentDeleteConfirmation(BaseModel):
    confirm_permanent: bool = False


class SingleMatchSideRequest(BaseModel):
    match_id: int
    side: str = Field(pattern="^[ABab]$")


class ConfirmationRequest(BaseModel):
    confirmation: str


class SettingsUpdate(BaseModel):
    display_similarity_threshold: float | None = Field(default=None, ge=0, le=1)
    compare_same_directory_files: bool | None = None
    blur_previews: bool | None = None
    image_workers: int | None = Field(default=None, ge=1, le=32)
    video_workers: int | None = Field(default=None, ge=1, le=2)
    thumbnail_max_size_mb: int | None = Field(default=None, ge=64, le=8192)
    storage_max_wait_seconds: float | None = Field(default=None, ge=5, le=86400)
    media_browse_roots: list[str] | None = Field(default=None, max_length=32)
    incremental_browse_roots: list[str] | None = Field(default=None, max_length=32)
    windows_path_mappings: dict[str, str] | None = Field(default=None, max_length=64)
