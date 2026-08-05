__all__ = ["create_api_app"]


def __getattr__(name: str):
    # Keep ``python -m mediadedup.api.server`` from importing the target module
    # once through this package before runpy executes it a second time.
    if name == "create_api_app":
        from mediadedup.api.server import create_api_app
        return create_api_app
    raise AttributeError(name)
