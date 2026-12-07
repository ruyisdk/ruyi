# ruff: disable[F401]  # these are intentional side-effect-only imports
from ..device import provision_cli
from ..mux.venv import venv_cli
from ..pluginhost import plugin_cli
from ..ruyipkg import admin_cli
from ..ruyipkg import entity_cli
from ..ruyipkg import install_cli
from ..ruyipkg import list_cli
from ..ruyipkg import news_cli
from ..ruyipkg import profile_cli
from ..ruyipkg import repo_cli
from ..ruyipkg import update_cli
from ..telemetry import telemetry_cli
from . import self_cli
from . import config_cli
from . import version_cli
