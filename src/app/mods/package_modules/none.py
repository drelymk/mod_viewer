"""The default module of every package-mod slot: this game has no package mods."""

from . import UnsupportedPackageMod, register


class _Unsupported:
    def _fail(self, *_args, **_kwargs):
        raise UnsupportedPackageMod("Package mods are not supported for this game.")


@register("package_index", "none")
class NoPackageIndex(_Unsupported):
    def detect(self, source, spec):
        return False

    index = _Unsupported._fail


@register("asset_link", "none")
class NoAssetLink(_Unsupported):
    link = _Unsupported._fail


@register("model_build", "none")
class NoModelBuild(_Unsupported):
    build = _Unsupported._fail
