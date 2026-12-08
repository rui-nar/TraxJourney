import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:traxjourney_client/src/core/store_review.dart';

class _FakePrompter implements ReviewPrompter {
  _FakePrompter({this.available = true, this.throwOnRequest = false});

  final bool available;
  final bool throwOnRequest;
  int requests = 0;

  @override
  Future<bool> isAvailable() async => available;

  @override
  Future<void> request() async {
    if (throwOnRequest) throw Exception('store down');
    requests++;
  }
}

const _kPrefKey = 'store_review_last_asked_version';

void main() {
  group('shouldAskForReview', () {
    test('first time asks', () {
      expect(
          shouldAskForReview(
              appVersion: 'v1.2.0',
              lastAskedVersion: null,
              isMobileStorePlatform: true),
          isTrue);
    });

    test('same version does not ask again', () {
      expect(
          shouldAskForReview(
              appVersion: 'v1.2.0',
              lastAskedVersion: 'v1.2.0',
              isMobileStorePlatform: true),
          isFalse);
    });

    test('a new version asks again', () {
      expect(
          shouldAskForReview(
              appVersion: 'v1.3.0',
              lastAskedVersion: 'v1.2.0',
              isMobileStorePlatform: true),
          isTrue);
    });

    test('a dev build never asks', () {
      expect(
          shouldAskForReview(
              appVersion: 'dev',
              lastAskedVersion: null,
              isMobileStorePlatform: true),
          isFalse);
    });

    test('a platform other than Android and iOS never asks', () {
      expect(
          shouldAskForReview(
              appVersion: 'v1.2.0',
              lastAskedVersion: null,
              isMobileStorePlatform: false),
          isFalse);
    });
  });

  group('StoreReview.maybeAsk', () {
    setUp(() => SharedPreferences.setMockInitialValues({}));

    StoreReview service(_FakePrompter prompter,
            {bool mobile = true, String version = 'v1.2.0'}) =>
        StoreReview(
            prompter: prompter,
            isMobileStorePlatform: mobile,
            appVersion: version);

    Future<String?> recorded() async =>
        (await SharedPreferences.getInstance()).getString(_kPrefKey);

    test('asks once and records the version', () async {
      final prompter = _FakePrompter();
      final s = service(prompter);
      await s.maybeAsk();
      expect(prompter.requests, 1);
      expect(await recorded(), 'v1.2.0');

      await s.maybeAsk();
      expect(prompter.requests, 1);
    });

    test('asks again for a new version', () async {
      final prompter = _FakePrompter();
      await service(prompter).maybeAsk();
      await service(prompter, version: 'v1.3.0').maybeAsk();
      expect(prompter.requests, 2);
      expect(await recorded(), 'v1.3.0');
    });

    test('unavailable: not asked and not recorded', () async {
      final prompter = _FakePrompter(available: false);
      await service(prompter).maybeAsk();
      expect(prompter.requests, 0);
      expect(await recorded(), isNull);
    });

    test('a prompter that throws: nothing escapes, nothing is recorded',
        () async {
      final prompter = _FakePrompter(throwOnRequest: true);
      await service(prompter).maybeAsk();
      expect(await recorded(), isNull);
    });

    test('a dev build or a non-store platform does nothing', () async {
      final prompter = _FakePrompter();
      await service(prompter, version: 'dev').maybeAsk();
      await service(prompter, mobile: false).maybeAsk();
      expect(prompter.requests, 0);
      expect(await recorded(), isNull);
    });
  });
}
