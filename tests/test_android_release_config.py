"""Android release-build invariants (issue #136).

The Flutter template produces an Android config that compiles, installs and runs
in debug, and is broken in release: no INTERNET permission outside the debug
manifest, a `com.example.*` applicationId, and the debug key used for signing.
None of that shows up in `flutter test` or `flutter analyze` — the first symptom
is an installed app that cannot reach the API.

These assertions are on the config files themselves, because that is where the
mistakes live.
"""
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ANDROID = Path(__file__).resolve().parent.parent / "flutter_client" / "android"
MAIN_MANIFEST = ANDROID / "app" / "src" / "main" / "AndroidManifest.xml"
BUILD_GRADLE = ANDROID / "app" / "build.gradle.kts"
SETTINGS_GRADLE = ANDROID / "settings.gradle.kts"
GRADLE_PROPERTIES = ANDROID / "gradle.properties"
WRAPPER_PROPERTIES = ANDROID / "gradle" / "wrapper" / "gradle-wrapper.properties"

ANDROID_NS = "http://schemas.android.com/apk/res/android"
PACKAGE = "com.traxjourney.app"
# Every out-of-band link a user can receive. Each needs its own pathPrefix in
# the App Links filter, or that link type silently opens in a browser.
DEEP_LINK_PREFIXES = ("/share", "/join", "/verify-email", "/reset-password")


def _attr(element, name):
    return element.get(f"{{{ANDROID_NS}}}{name}")


@pytest.fixture(scope="module")
def manifest():
    return ET.parse(MAIN_MANIFEST).getroot()


@pytest.fixture(scope="module")
def gradle():
    return BUILD_GRADLE.read_text(encoding="utf-8")


def test_internet_permission_is_in_the_main_manifest(manifest):
    """Declared in src/debug only, a release APK has no network access at all."""
    permissions = {_attr(node, "name") for node in manifest.findall("uses-permission")}
    assert "android.permission.INTERNET" in permissions


def test_location_permissions_survive(manifest):
    """The encounter picker defaults to the current position."""
    permissions = {_attr(node, "name") for node in manifest.findall("uses-permission")}
    assert "android.permission.ACCESS_FINE_LOCATION" in permissions
    assert "android.permission.ACCESS_COARSE_LOCATION" in permissions


def test_launcher_label_is_the_product_name(manifest):
    label = _attr(manifest.find("application"), "label")
    assert label == "TraxJourney"


def test_application_id_and_namespace_agree(gradle):
    """Both must be the published identity — it cannot change after release."""
    assert re.search(rf'applicationId\s*=\s*"{re.escape(PACKAGE)}"', gradle)
    assert re.search(rf'namespace\s*=\s*"{re.escape(PACKAGE)}"', gradle)
    assert "com.example" not in gradle


def test_main_activity_lives_in_the_namespace_package():
    """`.MainActivity` in the manifest resolves relative to the namespace."""
    activity = ANDROID / "app" / "src" / "main" / "kotlin" / Path(*PACKAGE.split(".")) / "MainActivity.kt"
    assert activity.is_file(), f"expected {activity}"
    kotlin_sources = list((ANDROID / "app" / "src" / "main" / "kotlin").rglob("MainActivity.kt"))
    assert kotlin_sources == [activity], f"stale activities: {kotlin_sources}"


def test_release_signing_prefers_a_real_keystore(gradle):
    """Debug signing is a documented local fallback, never the only option.

    A debug-signed APK on a release page cannot be upgraded by anyone who
    installed a properly signed one, and vice versa.
    """
    assert 'create("release")' in gradle
    assert "keystorePropertiesFile.exists()" in gradle
    assert 'signingConfigs.getByName("release")' in gradle
    # The template's unconditional assignment.
    assert not re.search(
        r'signingConfig\s*=\s*signingConfigs\.getByName\("debug"\)\s*\n\s*\}', gradle
    )


def test_no_template_todos_left(gradle):
    assert "TODO" not in gradle


def test_app_links_filter_covers_every_link_shape(manifest):
    activity = manifest.find("application/activity")
    verified = [
        node
        for node in activity.findall("intent-filter")
        if _attr(node, "autoVerify") == "true"
    ]
    assert verified, "no autoVerify intent-filter — links open in a browser"

    covered = set()
    for filter_node in verified:
        actions = {_attr(n, "name") for n in filter_node.findall("action")}
        categories = {_attr(n, "name") for n in filter_node.findall("category")}
        assert "android.intent.action.VIEW" in actions
        # BROWSABLE is what makes the filter match a link tapped in another app;
        # without it the filter is inert.
        assert "android.intent.category.BROWSABLE" in categories
        assert "android.intent.category.DEFAULT" in categories
        for data in filter_node.findall("data"):
            assert _attr(data, "scheme") == "https", "http links would not verify"
            assert _attr(data, "host") == "traxjourney.com"
            covered.add(_attr(data, "pathPrefix"))

    assert covered == set(DEEP_LINK_PREFIXES)


def test_deep_linking_is_enabled(manifest):
    """Without this the engine never hands the intent URL to go_router."""
    metadata = {
        _attr(node, "name"): _attr(node, "value")
        for node in manifest.findall("application/activity/meta-data")
    }
    assert metadata.get("flutter_deeplinking_enabled") == "true"


def test_release_has_no_cleartext_exemption():
    """The dev-server exemption must stay scoped to debug builds."""
    debug_config = (
        ANDROID / "app" / "src" / "debug" / "res" / "xml" / "network_security_config.xml"
    )
    assert debug_config.is_file()
    assert "networkSecurityConfig" not in MAIN_MANIFEST.read_text(encoding="utf-8")


# ── Android toolchain (#665) ─────────────────────────────────────────────────
# Flutter 3.50 refuses AGP below 9.1.1 and AGP 10, and warns below AGP 9.3.1 /
# Gradle 9.5.0. The app is on AGP's built-in Kotlin: Flutter has said it will
# drop support for apps that still apply the Kotlin Gradle plugin (KGP).

def _version(text):
    return tuple(int(part) for part in text.split("."))


def _properties(path):
    """The key=value pairs of a .properties file, comments skipped."""
    pairs = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "!")) or "=" not in line:
            continue
        key, value = line.split("=", 1)
        pairs[key.strip()] = value.strip()
    return pairs


def test_agp_is_9_at_or_above_9_3_1():
    settings = SETTINGS_GRADLE.read_text(encoding="utf-8")
    match = re.search(
        r'id\("com\.android\.application"\)\s+version\s+"([0-9.]+)"', settings
    )
    assert match, "AGP version not found in settings.gradle.kts"
    version = _version(match.group(1))
    assert version[0] == 9, f"Flutter 3.50 supports AGP 9.x only, got {match.group(1)}"
    assert version >= (9, 3, 1), f"Flutter 3.50 warns below AGP 9.3.1, got {match.group(1)}"


@pytest.mark.parametrize("path", [SETTINGS_GRADLE, BUILD_GRADLE], ids=lambda p: p.name)
def test_no_kotlin_gradle_plugin_is_declared(path):
    """Built-in Kotlin replaces KGP: with it on, AGP 9 refuses a module that applies KGP."""
    script = path.read_text(encoding="utf-8")
    assert not re.search(
        r'id\(\s*"(org\.jetbrains\.kotlin\.android|kotlin-android)"\s*\)', script
    )
    assert not re.search(r'kotlin\(\s*"android"\s*\)', script)


def test_built_in_kotlin_is_on():
    assert _properties(GRADLE_PROPERTIES).get("android.builtInKotlin") == "true"


def test_gradle_wrapper_is_at_least_9_5_0():
    url = _properties(WRAPPER_PROPERTIES)["distributionUrl"]
    match = re.search(r"/gradle-([0-9.]+)-(all|bin)\.zip$", url)
    assert match, f"unexpected distributionUrl: {url}"
    assert _version(match.group(1)) >= (9, 5, 0), (
        f"Flutter 3.50 warns below Gradle 9.5.0, got {match.group(1)}"
    )


def test_gradle_wrapper_pins_the_distribution_hash():
    """The wrapper refuses a downloaded zip whose SHA-256 differs from this."""
    checksum = _properties(WRAPPER_PROPERTIES).get("distributionSha256Sum", "")
    assert re.fullmatch(r"[0-9a-f]{64}", checksum), f"not a SHA-256: {checksum!r}"
