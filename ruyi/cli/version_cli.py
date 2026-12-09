import argparse
from typing import TYPE_CHECKING

from ..i18n import _
from .cmd import RootCommand

if TYPE_CHECKING:
    from ..config import GlobalConfig
    from .completion import ArgumentParser


class VersionCommand(
    RootCommand,
    cmd="version",
    help=_("Print version information"),
):
    @classmethod
    def configure_args(cls, gc: "GlobalConfig", p: "ArgumentParser") -> None:
        pass

    @classmethod
    def main(cls, cfg: "GlobalConfig", args: argparse.Namespace) -> int:
        return cli_version(cfg, args)


def cli_version(cfg: "GlobalConfig", args: argparse.Namespace) -> int:
    import ruyi

    from ..ruyipkg.host import get_native_host
    from ..version import COPYRIGHT_NOTICE, MPL_REDIST_NOTICE, RUYI_SEMVER

    print(
        _("Ruyi {version}\n\nRunning on {host}.").format(
            version=RUYI_SEMVER,
            host=get_native_host(),
        )
    )

    if cfg.is_installation_externally_managed:
        print(_("This Ruyi installation is externally managed."))

    print()

    cfg.logger.stdout(_(COPYRIGHT_NOTICE))

    # Output the MPL notice only when we actually bundle and depend on the
    # MPL component(s), which right now is only certifi. Keep the condition
    # synced with __main__.py.
    if hasattr(ruyi, "__compiled__") and ruyi.__compiled__.standalone:
        cfg.logger.stdout(_(MPL_REDIST_NOTICE))

    return 0
