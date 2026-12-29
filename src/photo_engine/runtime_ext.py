"""The ONLY access point for read-only external modules (color_engine, ppe, snow, lama, metadata...)."""
from __future__ import annotations

from types import SimpleNamespace

from . import bootstrap


def ext() -> SimpleNamespace:
    return bootstrap.external_modules()


def ensure_ready(*, install_p5: bool = False) -> SimpleNamespace:
    """Return the core external modules (no P5 wrapper install by default).

    ``install_p5=True`` is a legacy opt-in for old callers of the retired P5 outer-contour
    wrapper only; the normal P6S pipeline never installs or imports it.
    """
    if install_p5:
        bootstrap.ensure_p5_installed()
    return bootstrap.external_modules()


def ensure_p5(preset_name: str | None = None) -> dict:
    return bootstrap.ensure_p5_installed(preset_name=preset_name, use_speedup=None)


def active_contour_preset() -> str:
    return bootstrap.active_contour_preset()


def assert_external_ready() -> dict:
    """Lightweight readiness check of the CORE color/retouch/metadata chain only.

    snow_engine / lama_engine are deliberately NOT checked: they are optional lazy modules.
    """
    missing: list[str] = []
    try:
        e = ext()
    except Exception as exc:  # pragma: no cover
        return {"ready": False, "missing": ["external_modules"], "error": f"{type(exc).__name__}: {exc}"}
    for name in (
        "color_engine", "region_color_engine", "retouch_engine", "portrait_pro_engine",
        "metadata_engine", "io_utils",
    ):
        if not hasattr(e, name):
            missing.append(name)
    return {
        "ready": not missing,
        "missing": missing,
        "p5_installed": bootstrap.is_p5_installed(),
        "retouch_engine": "p6s-native",
        "optional_lazy_modules": ["snow_engine", "lama_engine", "photo_workflow"],
    }
