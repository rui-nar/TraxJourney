/// Asks for a store review with the operating system's own prompt, after a
/// finished export (issue #714): a finished poster's card dismissed, a video
/// downloaded or its finished card dismissed.
///
/// System prompt only — no pre-screen, no reward, no custom dialog — and at
/// most once per feature release (`x.y`), remembered in `shared_preferences`. A no-op on
/// web, on platforms other than Android and iOS, and in a dev build (version
/// `'dev'`). Nothing here may ever reach the user or break an export flow: every
/// failure is swallowed.
library;

import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'app_version.dart';

const _kLastAskedPrefKey = 'store_review_last_asked_version';

final _versionPattern = RegExp(r'^v?(\d+)\.(\d+)(\.\d+.*)?$');

/// The feature release of [appVersion] (`v0.56.1` -> `0.56`), or null for
/// `'dev'` and anything that is not `v?X.Y(.Z...)`. A patch release is the
/// same feature release, so it does not ask again.
String? reviewVersionKey(String appVersion) {
  final m = _versionPattern.firstMatch(appVersion);
  return m == null ? null : '${m[1]}.${m[2]}';
}

/// Whether to ask now: never in a dev build, with an unparseable version or
/// off the store platforms, and once per feature release — [lastAskedVersion]
/// is the [reviewVersionKey] last asked, if any.
bool shouldAskForReview({
  required String appVersion,
  required String? lastAskedVersion,
  required bool isMobileStorePlatform,
}) {
  if (!isMobileStorePlatform) return false;
  final key = reviewVersionKey(appVersion);
  if (key == null) return false;
  return lastAskedVersion != key;
}

/// The store's review prompt; abstract so tests need no store.
abstract class ReviewPrompter {
  Future<bool> isAvailable();
  Future<void> request();
}

/// [ReviewPrompter] over the `traxjourney/store_review` channel that
/// `MainActivity` and `AppDelegate` answer. Not the `in_app_review` plugin,
/// which cannot build with AGP 9's built-in Kotlin.
class ChannelReviewPrompter implements ReviewPrompter {
  static const _channel = MethodChannel('traxjourney/store_review');

  /// A channel that is missing or fails is a store that is not available.
  @override
  Future<bool> isAvailable() async {
    try {
      return await _channel.invokeMethod<bool>('isAvailable') ?? false;
    } on MissingPluginException {
      return false;
    } on PlatformException {
      return false;
    }
  }

  /// Throws `PlatformException` when the store refuses; `StoreReview` swallows it.
  @override
  Future<void> request() => _channel.invokeMethod<void>('request');
}

bool get _runsOnStorePlatform =>
    !kIsWeb &&
    (defaultTargetPlatform == TargetPlatform.android ||
        defaultTargetPlatform == TargetPlatform.iOS);

class StoreReview {
  StoreReview({
    this._prompter,
    Future<SharedPreferences> Function()? preferences,
    bool? isMobileStorePlatform,
    this._appVersion = kClientVersion,
  })  : _preferences = preferences ?? SharedPreferences.getInstance,
        _isMobileStorePlatform = isMobileStorePlatform ?? _runsOnStorePlatform;

  // Built lazily so a test or a web build never touches the plugin.
  ReviewPrompter? _prompter;
  final Future<SharedPreferences> Function() _preferences;
  final bool _isMobileStorePlatform;
  final String _appVersion;

  /// Asks if this version has not asked yet. Call it unawaited, after the
  /// success UI is up; it never throws.
  ///
  /// The version is recorded only once the prompt has been requested, and not
  /// when the store reports it unavailable, so a later export may try again. A
  /// plugin failure during the request is not recorded either.
  Future<void> maybeAsk() async {
    try {
      // Cheap gate before touching preferences: dev builds and web stop here.
      if (!shouldAskForReview(
        appVersion: _appVersion,
        lastAskedVersion: null,
        isMobileStorePlatform: _isMobileStorePlatform,
      )) {
        return;
      }
      final prefs = await _preferences();
      if (!shouldAskForReview(
        appVersion: _appVersion,
        lastAskedVersion: prefs.getString(_kLastAskedPrefKey),
        isMobileStorePlatform: _isMobileStorePlatform,
      )) {
        return;
      }
      final prompter = _prompter ??= ChannelReviewPrompter();
      if (!await prompter.isAvailable()) return;
      await prompter.request();
      await prefs.setString(_kLastAskedPrefKey, reviewVersionKey(_appVersion)!);
    } catch (e) {
      debugPrint('store review skipped: $e');
    }
  }
}

/// What the export screens call; replace in tests that need a fake.
StoreReview storeReview = StoreReview();
