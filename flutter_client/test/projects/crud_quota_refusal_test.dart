/// A save refused on a plan limit is recorded, not reported as an error (#716).
///
/// Every create/update path the trip dialogs call hands a `quota_exceeded`
/// 402 to [ProjectQuotaMixin.recordQuotaRefusal] and leaves `error` alone, so
/// the dialog opens the upgrade sheet instead of a red banner. Any other
/// failure still sets `error`, as before. A refused trip-date edit also puts
/// back the dates the server holds.
library;

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/project_data_cache.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';

const _ref = ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');

final _refusal = jsonEncode({
  'detail': 'This would make the trip longer than your plan allows.',
  'code': 'quota_exceeded',
  'resource': 'trip_days',
  'plan': 'free',
  'limit': 30,
  'used': 30,
  'needed': 31,
});

/// Every request answers [status] with [body].
void _answer(int status, String body) {
  api = ApiClient(
      baseUrl: '',
      httpClient: MockClient((_) async => http.Response(body, status)));
}

ProjectNotifier _notifier() => ProjectNotifier(ProjectService())..ref = _ref;

/// Each save path, called with enough to reach the server. Returns whether
/// the save reported success.
final Map<String, Future<bool> Function(ProjectNotifier)> _saves = {
  'createMemory': (n) =>
      n.createMemory(date: '2026-01-01', geoMode: 'start_of_day'),
  'updateMemory': (n) =>
      n.updateMemory('m1', date: '2026-01-01', geoMode: 'start_of_day'),
  'createJournal': (n) =>
      n.createJournal(date: '2026-01-01', geoMode: 'start_of_day'),
  'updateJournal': (n) =>
      n.updateJournal('j1', date: '2026-01-01', geoMode: 'start_of_day'),
  'addSegment': (n) async =>
      (await n.addSegment(
              segmentType: 'flight',
              label: 'Paris - Lyon',
              startLat: 48.8,
              startLon: 2.3,
              endLat: 45.7,
              endLon: 4.8,
              date: '2026-01-01'))
          .isNotEmpty,
  'updateSegment': (n) => n.updateSegment('s1',
      segmentType: 'flight',
      label: 'Paris - Lyon',
      startLat: 48.8,
      startLon: 2.3,
      endLat: 45.7,
      endLon: 4.8,
      date: '2026-01-01'),
  'createPerson': (n) async => await n.createPerson(name: 'Alice') != null,
  'updatePerson': (n) => n.updatePerson(1, name: 'Alice'),
  'createEncounter': (n) => n.createEncounter(
      personId: 1, date: '2026-01-01', geoMode: 'custom', lat: 1, lon: 1),
  'updateEncounter': (n) => n.updateEncounter('e1',
      personId: 1, date: '2026-01-01', geoMode: 'custom', lat: 1, lon: 1),
};

void main() {
  final savedApi = api;
  setUp(() => projectDataCache.resetForTest());
  tearDown(() => api = savedApi);

  for (final entry in _saves.entries) {
    group(entry.key, () {
      test('a plan refusal is recorded, with no error', () async {
        _answer(402, _refusal);
        final n = _notifier();

        expect(await entry.value(n), isFalse);
        expect(n.error, isNull);
        expect(n.takeQuotaError()?.resource, 'trip_days');
      });

      test('any other failure sets the error and records nothing', () async {
        _answer(500, '{"detail":"Server exploded"}');
        final n = _notifier();

        expect(await entry.value(n), isFalse);
        expect(n.error, 'Server exploded');
        expect(n.takeQuotaError(), isNull);
      });
    });
  }

  group('setTripDates', () {
    ProjectNotifier dated() => _notifier()
      ..itemsFacetWriter.setTripStart('2026-06-01')
      ..itemsFacetWriter.setTripEnd('2026-06-14');

    test('a refused edit puts back the dates and records the refusal',
        () async {
      _answer(402, _refusal);
      final n = dated();

      expect(await n.setTripDates('2026-06-01', '2026-08-30'), isFalse);
      expect(n.itemsFacet.tripStart, '2026-06-01');
      expect(n.itemsFacet.tripEnd, '2026-06-14');
      expect(n.error, isNull);
      expect(n.takeQuotaError()?.resource, 'trip_days');
    });

    test('any other failure puts back the dates and sets the error', () async {
      _answer(500, '{"detail":"Server exploded"}');
      final n = dated();

      expect(await n.setTripDates('2026-06-01', '2026-06-20'), isFalse);
      expect(n.itemsFacet.tripEnd, '2026-06-14');
      expect(n.error, 'Server exploded');
      expect(n.takeQuotaError(), isNull);
    });

    test('an accepted edit keeps the new dates', () async {
      _answer(200, '{}');
      final n = dated();

      expect(await n.setTripDates('2026-06-01', '2026-06-20'), isTrue);
      expect(n.itemsFacet.tripEnd, '2026-06-20');
    });

    test('unchanged dates send nothing and succeed', () async {
      var requests = 0;
      api = ApiClient(
          baseUrl: '',
          httpClient: MockClient((_) async {
            requests++;
            return http.Response('{}', 200);
          }));
      final n = dated();

      expect(await n.setTripDates('2026-06-01', '2026-06-14'), isTrue);
      expect(requests, 0);
    });
  });
}
