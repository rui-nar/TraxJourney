/// Every request that names a trip in a body or a query sends its `trip_id`
/// — never its name, never an `owner` (issue #681, U4). The ref here is a
/// friend's trip whose name differs from its id, so a request still built
/// from the name, or still carrying the owner, shows.
library;

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/polarsteps_import_notifier.dart';
import 'package:traxjourney_client/src/projects/project_data_cache.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/projects/strava_import_notifier.dart';

const _ref = ProjectRef(
    id: 'a1b2c3', name: 'Lac & Co', ownerId: 7, role: 'editor');

/// Every request sent, in order.
final List<http.Request> _sent = [];

const _emptyGeo = '{"type": "FeatureCollection", "features": []}';

ApiClient _client() => ApiClient(
    baseUrl: '',
    httpClient: MockClient((req) async {
      _sent.add(req);
      if (req.url.path.startsWith('/api/geo/')) {
        return http.Response(_emptyGeo, 200);
      }
      if (req.url.path.startsWith('/api/polarsteps/trips/')) {
        return http.Response('[]', 200);
      }
      if (req.url.path == '/api/strava/activities') {
        return http.Response('{"activities": []}', 200);
      }
      return http.Response('{"id": 1}', 200);
    }));

http.Request _only(String method, String path) =>
    _sent.singleWhere((r) => r.method == method && r.url.path == path);

Map<String, dynamic> _body(http.Request r) =>
    jsonDecode(r.body) as Map<String, dynamic>;

/// The body names the trip by id alone, and the URL carries no owner.
void _expectTripIdBody(http.Request r) {
  final body = _body(r);
  expect(body['trip_id'], 'a1b2c3');
  expect(body.containsKey('project_name'), isFalse);
  expect(body.containsKey('project'), isFalse);
  expect(body.containsKey('owner'), isFalse);
  expect(r.url.queryParameters, isEmpty);
}

void main() {
  setUp(() {
    projectDataCache.resetForTest();
    resetInFlightFetches();
    _sent.clear();
    api = _client();
  });

  group('content bodies', () {
    ProjectNotifier notifier() => ProjectNotifier(ProjectService())..ref = _ref;

    test('POST /api/people/', () async {
      await notifier().createPerson(name: 'Ana');
      _expectTripIdBody(_only('POST', '/api/people/'));
    });

    test('POST /api/groups/', () async {
      await notifier().createGroup(name: 'Climbers');
      _expectTripIdBody(_only('POST', '/api/groups/'));
    });

    test('POST /api/encounters/', () async {
      await notifier().createEncounter(
          personId: 1, date: '2026-01-01', geoMode: 'start_of_day');
      _expectTripIdBody(_only('POST', '/api/encounters/'));
    });

    test('POST /api/journal/', () async {
      await notifier().createJournal(
          date: '2026-01-01', geoMode: 'start_of_day', description: 'Tired');
      _expectTripIdBody(_only('POST', '/api/journal/'));
    });

    test('POST /api/memories/', () async {
      await notifier().createMemory(
          date: '2026-01-01', geoMode: 'start_of_day', name: 'Summit');
      _expectTripIdBody(_only('POST', '/api/memories/'));
    });
  });

  group('geo queries', () {
    void expectTripIdQuery(http.Request r) {
      expect(r.url.queryParameters['trip_id'], 'a1b2c3');
      expect(r.url.queryParameters.containsKey('name'), isFalse);
      expect(r.url.queryParameters.containsKey('owner'), isFalse);
    }

    test('GET /api/geo/project', () async {
      await ProjectService().fetchFullGeoUncached(_ref);
      final r = _only('GET', '/api/geo/project');
      expectTripIdQuery(r);
      expect(r.url.queryParameters['encoded'], '1');
    });

    test('GET /api/geo/project/simplified', () async {
      await ProjectService().getSimplifiedGeo(_ref, 6.4);
      final r = _only('GET', '/api/geo/project/simplified');
      expectTripIdQuery(r);
      expect(r.url.queryParameters['zoom'], '6.4');
    });

    test('GET /api/geo/project/low-res', () async {
      await ProjectService().getLowResGeo(_ref);
      expectTripIdQuery(_only('GET', '/api/geo/project/low-res'));
    });

    test('two trips sharing a name are fetched apart: the in-flight dedup is '
        'keyed by trip id', () async {
      const twin = ProjectRef(id: 'z9y8x7', name: 'Lac & Co', role: 'owner');
      await Future.wait([
        ProjectService().getLowResGeo(_ref),
        ProjectService().getLowResGeo(twin),
      ]);
      expect([
        for (final r in _sent) r.url.queryParameters['trip_id'],
      ]..sort(), ['a1b2c3', 'z9y8x7']);
    });
  });

  test('Polarsteps steps name the trip with ?for_trip=<trip_id>', () async {
    final n = PolarstepsImportNotifier(client: api)..projectRef = _ref;
    await n.selectTrip({'id': 42, 'name': 'Alps'});

    final r = _only('GET', '/api/polarsteps/trips/42/steps');
    expect(r.url.queryParameters, {'for_trip': 'a1b2c3'});
  });

  test('Strava activities name the trip with ?trip_id=', () async {
    await StravaImportNotifier(apiClient: api).load(ref: _ref);

    final r = _only('GET', '/api/strava/activities');
    expect(r.url.queryParameters['trip_id'], 'a1b2c3');
    expect(r.url.queryParameters.containsKey('project'), isFalse);
    expect(r.url.queryParameters.containsKey('owner'), isFalse);
  });
}
