import tomlkit

from ruyi.ruyipkg.canonical_dump import dumps_canonical_package_manifest_toml
from ruyi.ruyipkg.pkg_manifest import PackageManifest


def test_canonical_dump_formats_integration_hooks_sorted_by_id() -> None:
    pm = PackageManifest(
        {
            "format": "v1",
            "kind": ["binary"],
            "metadata": {
                "desc": "d",
                "vendor": {"name": "v", "eula": None},
                "integrations": [
                    {"id": "z-hook", "kind": "launcher"},
                    {
                        "id": "a-hook",
                        "kind": "launcher",
                        "params": {"path": "share/applications/demo.desktop"},
                    },
                ],
            },
            "distfiles": [],
        }
    )

    dumped = dumps_canonical_package_manifest_toml(pm)

    assert "[[metadata.integrations]]" in dumped
    assert dumped.count("[metadata.integrations.params]") == 1
    assert dumped.index('id = "a-hook"') < dumped.index('id = "z-hook"')

    reparsed = PackageManifest(tomlkit.parse(dumped))
    hooks = reparsed.integration_hooks
    assert [hook.hook_id for hook in hooks] == ["a-hook", "z-hook"]
    assert hooks[0].kind == "launcher"
    assert hooks[0].params == {"path": "share/applications/demo.desktop"}
    assert hooks[1].kind == "launcher"
    assert hooks[1].params == {}
    reparsed_raw = reparsed.to_raw()
    assert "integrations" in reparsed_raw["metadata"]  # for pyright
    assert "params" not in reparsed_raw["metadata"]["integrations"][1]
