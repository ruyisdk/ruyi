RUYI = ruyi_plugin_rev(1)


def generate_integration_v1(ctx):
    rendered = RUYI.jinja2.render(
        "{{ greeting | default('unbound') }}:{{ hook }}",
        context={"hook": ctx.hook_id},
    )
    return [ctx.file("data_home", "result.txt", rendered)]
