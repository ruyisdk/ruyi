import pytest

from ruyi.ruyipkg.pkg_manifest import InputPackageManifestType, PackageManifest


def _make_manifest(integrations: object) -> PackageManifest:
    data: InputPackageManifestType = {
        "format": "v1",
        "kind": ["binary"],
        "metadata": {
            "desc": "d",
            "vendor": {"name": "v", "eula": None},
            "integrations": integrations,  # type: ignore[typeddict-item]
        },
        "distfiles": [],
    }
    return PackageManifest(data)


def test_integration_hooks_sorted_with_default_params() -> None:
    pm = PackageManifest(
        {
            "format": "v1",
            "kind": ["binary"],
            "metadata": {
                "desc": "d",
                "vendor": {"name": "v", "eula": None},
                "integrations": [
                    {"id": "z", "kind": "launcher"},
                    {"id": "a", "kind": "launcher", "params": {"path": "x"}},
                ],
            },
            "distfiles": [],
        }
    )
    assert [h.hook_id for h in pm.integration_hooks] == ["a", "z"]
    assert pm.integration_hooks[0].params == {"path": "x"}
    assert pm.integration_hooks[1].params == {}


def test_integration_hooks_absent_is_empty() -> None:
    pm = PackageManifest(
        {
            "format": "v1",
            "kind": ["binary"],
            "metadata": {
                "desc": "d",
                "vendor": {"name": "v", "eula": None},
            },
            "distfiles": [],
        }
    )
    assert pm.integration_hooks == ()


@pytest.mark.parametrize(
    "hook",
    [
        {"kind": "launcher"},
        {"id": 1, "kind": "launcher"},
        {"id": "a"},
        {"id": "a", "kind": 2},
        {"id": "a", "kind": "launcher", "params": "not-a-table"},
        {"id": "a", "kind": "launcher", "params": ["not-a-table"]},
        {"id": "a", "kind": "launcher", "params": {1: "non-string-key"}},
        {"id": "a", "kind": "launcher", "params": {"nested": [{2: "bad"}]}},
    ],
)
def test_integration_hooks_reject_invalid_shape(hook: object) -> None:
    pm = _make_manifest([hook])
    with pytest.raises(ValueError):
        _ = pm.integration_hooks


def test_integration_hooks_reject_duplicate_ids() -> None:
    pm = _make_manifest(
        [
            {"id": "a", "kind": "launcher"},
            {"id": "a", "kind": "launcher"},
        ]
    )
    with pytest.raises(ValueError):
        _ = pm.integration_hooks
