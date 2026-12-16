RUYI = ruyi_plugin_rev(1)


def generate_integration_v1(ctx):
    RUYI.jinja2.render("{{ greeting | default('unbound') }}")
    fail("boom")
