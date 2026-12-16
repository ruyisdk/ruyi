"""Plugin-facing API for the ``jinja2-v1`` feature."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

from ..ruyipkg.integrations.templates import render_jinja2

_base_context_var: ContextVar[Mapping[str, object] | None] = ContextVar(
    "ruyi_plugin_jinja2_base_context",
    default=None,
)


class RuyiPluginJinja2API:
    """The ``RUYI.jinja2`` namespace exposed to plugins."""

    def render(
        self,
        template: str,
        context: Mapping[str, object] | None = None,
        filters: Mapping[str, Callable[..., object]] | None = None,
    ) -> str:
        """Render ``template`` with the currently bound base context."""
        return render_jinja2(
            template,
            base_context=_base_context_var.get(),
            context=context,
            filters=filters,
        )

    @contextmanager
    def bind_base_context(
        self,
        base_context: Mapping[str, object],
    ) -> Iterator[None]:
        """Bind ``base_context`` for the duration of the context manager."""
        token = _base_context_var.set(base_context)
        try:
            yield
        finally:
            _base_context_var.reset(token)
