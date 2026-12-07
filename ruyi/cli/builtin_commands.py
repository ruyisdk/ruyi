# ruff: disable[F401]  # these are intentional side-effect-only imports
from ..device import provision_cli
from ..mux.venv import venv_cli
from ..pluginhost import plugin_cli
from ..ruyipkg import (
    admin_cli,
    entity_cli,
    install_cli,
    list_cli,
    news_cli,
    profile_cli,
    repo_cli,
    update_cli,
)
from ..telemetry import telemetry_cli
from . import config_cli, self_cli, version_cli
