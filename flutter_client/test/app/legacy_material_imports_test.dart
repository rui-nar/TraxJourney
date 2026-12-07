// Guard for the removal of MaterialUiCompatibilityBridge (#674).
//
// Without the bridge, a widget from a package that still imports the SDK's
// material.dart (or cupertino.dart) reads the SDK's Theme / CupertinoTheme,
// localizations or Material, none of which the app provides. It either throws
// or, worse, silently falls back to default colours and fonts. So every
// resolved package that imports either library is listed below with the reason
// it is harmless. A new package, or one that leaves, fails the test: check
// whether the app renders a widget from it that reads the SDK theme,
// localizations or Material. test/app/third_party_widgets_test.dart covers the
// loud failures. Shaped like test/brand/no_legacy_brand_test.dart.

import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

const _material = 'package:flutter/material.dart';
const _cupertino = 'package:flutter/cupertino.dart';

/// Packages importing material.dart, with why that is harmless.
const _allowedMaterial = <String, String>{
  'fl_chart': 'Theme.of only in CandlestickChart; the app uses LineChart and '
      'PieChart',
  'flutter_map': 'SDK Material widgets only in its attribution widgets, which '
      'the app does not use',
  'flutter_map_animations': 'import only, nothing theme-dependent rendered',
  'geolocator_web': 'import only, no widgets',
  'google_sign_in': 'import only, no theme-dependent widgets',
  'google_sign_in_web': 'vendored (third_party/google_sign_in_web); import '
      'only, no theme-dependent widgets',
  'in_app_purchase_android': 'import only, in Play Billing data wrappers; no '
      'widgets',
  'in_app_purchase_storekit': 'import only, in the StoreKit payment queue '
      'wrapper; no widgets',
  'leak_tracker_flutter_testing':'test-only dependency, never rendered in '
      'the app',
  'nested': 'import only, nothing theme-dependent rendered',
  'sign_in_with_apple': 'import only; the button is a CupertinoButton '
      '(see the cupertino allowlist)',
  'sign_in_with_apple_platform_interface': 'import only, no widgets',
  'url_launcher_web': 'import only, no widgets',
  'vector_map_tiles': 'import only in the app\'s usage, no theme-dependent '
      'widgets',
  'vector_tile_renderer': 'import only (comments), no widgets',
};

/// Packages importing cupertino.dart, with why that is harmless.
const _allowedCupertino = <String, String>{
  'leak_tracker_flutter_testing': 'test-only dependency, never rendered in '
      'the app',
  'sign_in_with_apple': 'draws its button as an SDK CupertinoButton with '
      'explicit colours and text style. Accepted effect: the disabled fill '
      '(while Apple\'s script loads or sign-in is busy) follows the platform '
      'brightness, not the app theme; checked on validation (#674, D5)',
};

/// The SDK's own packages, and the design libraries whose migration utilities
/// import the SDK libraries by design.
const _skipPackages = {
  'flutter',
  'flutter_test',
  'flutter_localizations',
  'flutter_web_plugins',
  'sky_engine',
  'material_ui',
  'cupertino_ui',
};

/// Resolved package name -> its lib/ directory. `flutter test` runs from the
/// package root, where `.dart_tool/package_config.json` lives.
Map<String, Directory> _packageLibs() {
  final config = File('.dart_tool/package_config.json');
  expect(config.existsSync(), isTrue,
      reason: 'run `flutter pub get` first: ${config.path} is missing');
  final json = jsonDecode(config.readAsStringSync()) as Map<String, dynamic>;
  final base = config.parent.uri;
  final libs = <String, Directory>{};
  for (final p in (json['packages'] as List).cast<Map<String, dynamic>>()) {
    final name = p['name'] as String;
    // The app itself is checked by the last test.
    if (_skipPackages.contains(name) || name == 'traxjourney_client') continue;
    var rootUri = p['rootUri'] as String;
    if (!rootUri.endsWith('/')) rootUri = '$rootUri/';
    final lib = Directory.fromUri(
        base.resolve(rootUri).resolve(p['packageUri'] as String? ?? 'lib/'));
    if (lib.existsSync()) libs[name] = lib;
  }
  return libs;
}

/// Packages whose lib/ imports [library], found by scanning the .dart files.
Set<String> _importers(Map<String, Directory> libs, String library) {
  final pattern = RegExp('''import\\s+['"]${RegExp.escape(library)}['"]''');
  return {
    for (final e in libs.entries)
      if (e.value
          .listSync(recursive: true, followLinks: false)
          .whereType<File>()
          .where((f) => f.path.endsWith('.dart'))
          .any((f) => pattern.hasMatch(f.readAsStringSync())))
        e.key,
  };
}

void _expectMatches(
    Set<String> found, Map<String, String> allowed, String library) {
  final unexpected = found.difference(allowed.keys.toSet()).toList()..sort();
  final stale = allowed.keys.toSet().difference(found).toList()..sort();
  expect(unexpected, isEmpty,
      reason: 'New package(s) importing $library: $unexpected. Check whether '
          'the app renders a widget from it that reads the SDK Theme / '
          'CupertinoTheme, localizations or Material (the bridge is gone, '
          'see #674); if harmless, allowlist it with the reason.');
  expect(stale, isEmpty,
      reason: 'Package(s) no longer importing $library (or no longer '
          'resolved): $stale. Remove them from the allowlist.');
}

/// Dart files under [dir] that import the SDK's material.dart.
List<String> _filesImporting(String dir, String library) {
  final pattern = RegExp('''import\\s+['"]${RegExp.escape(library)}['"]''');
  return [
    for (final f in Directory(dir)
        .listSync(recursive: true, followLinks: false)
        .whereType<File>()
        .where((f) => f.path.endsWith('.dart')))
      if (pattern.hasMatch(f.readAsStringSync())) f.path.replaceAll(r'\', '/'),
  ];
}

void main() {
  late Map<String, Directory> libs;
  setUpAll(() => libs = _packageLibs());

  test('packages importing material.dart are all known and harmless', () {
    _expectMatches(_importers(libs, _material), _allowedMaterial, _material);
  });

  test('packages importing cupertino.dart are all known and harmless', () {
    _expectMatches(
        _importers(libs, _cupertino), _allowedCupertino, _cupertino);
  });

  test('the scan sees the packages (it is not vacuous)', () {
    expect(libs.keys, containsAll(['fl_chart', 'flutter_map']));
    expect(_importers(libs, _material), isNotEmpty);
  });

  test('the app imports material_ui, never the SDK material.dart', () {
    final offenders = [
      ..._filesImporting('lib', _material),
      ..._filesImporting('test', _material),
    ];
    expect(offenders, isEmpty,
        reason: 'import package:material_ui/material_ui.dart instead');
  });
}
