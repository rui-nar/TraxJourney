// Tests the trip-video request flow (docs/plans/TRIP_VIDEO_PLAN.md, U7) against a
// fake HTTP client: the polyline encoder the consent geometry is sent in,
// building that geometry on the device, and VideoRequestNotifier's phases —
// above all that decrypted geometry leaves the device only after consent —
// and the preview flow (docs/plans/VIDEO_PREVIEW_PLAN.md, U4) on a fake clock,
// including when no video can be made, the phase a preview's consent step
// puts back (F-a) and the plan it reloads with the geometry (F2-1); and the
// length options (docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md, U6): 10 s, real-time,
// selection only, consent geometry kept to the request's scope (D9), a
// declined full trip that still offers the selection (review I1-1), and an
// older server without them; and the format
// (docs/plans/MOBILE_VIDEO_FORMAT_PLAN.md, U4): Wide by default, Mobile when
// chosen, the preview out of date on a change, none to an older server; and
// the plan loaded once (docs/plans/VIDEO_PLAN_ONCE_PLAN.md, U2): both scopes in
// one plan sent `selection_days`, toggles that send nothing, consent only at
// Preview and Create, declining Create's back to the options, a selection
// that can't be made, and a server without `both_scopes`.

import 'dart:async';
import 'dart:convert';
import 'dart:math' show max;
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/api/video_api.dart'
    show VideoPlan, kVideoLengths;
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/map/polyline_decoder.dart';
import 'package:traxjourney_client/src/projects/video_job_notifier.dart';
import 'package:traxjourney_client/src/projects/video_selection.dart';

http.Response _json(int status, Object body) => http.Response(
      jsonEncode(body),
      status,
      headers: {'content-type': 'application/json'},
    );

const quotaOne = {'limit': 1, 'used': 0, 'remaining': 1};
const quotaNone = {'limit': 1, 'used': 1, 'remaining': 0};
const quotaUnlimited = {'limit': null, 'used': 3, 'remaining': null};

/// A real-time video of [days] days at [s] seconds a day, roughly as
/// `src/video/options.py` computes it: the days' seconds plus about 4 s of
/// cards, at least 10 s; null over 180 s or with no day.
double? realTimeLength(int days, double s) {
  if (days == 0) return null;
  final total = max(10.0, days * s + 4.0);
  return total > 180 ? null : total;
}

/// `real_time_lengths` for [days] days, every 0.5 s step as the server sends.
Map<String, double?> realTimeLengthsFor(int days) => {
      for (var k = 1; k <= 20; k++)
        (k / 2).toStringAsFixed(1): realTimeLength(days, k / 2),
    };

/// A current server's plan of a 3-day trip, which answers both scopes
/// (docs/plans/VIDEO_PLAN_ONCE_PLAN.md, D1, D8). [olderServer]: a server
/// older than VIDEO_LENGTH_OPTIONS_PLAN, without 10 s, `days`,
/// `real_time_lengths` or `both_scopes`.
Map<String, dynamic> planJson(
        {bool available = true,
        Map<String, dynamic> quota = quotaOne,
        bool olderServer = false}) =>
    {
      'available': available,
      'length_s': 60,
      'legs': 3,
      'clips': [],
      'clip_counts': {if (!olderServer) '10': 1, '30': 2, '60': 3, '90': 3},
      if (!olderServer) ...{
        'days': 3,
        'real_time_lengths': realTimeLengthsFor(3),
        'both_scopes': true,
        'selection': null,
      },
      'skipped': [],
      'consent_required': [],
      'quota': quota,
      'resolutions': [720],
    };

/// A pending scope (D4): an encrypted trip planned without its geometry,
/// whose [days] are known from dates alone.
Map<String, dynamic> pendingScope(int days) => {
      'legs': 0,
      'clip_counts': {'10': 0, '30': 0, '60': 0, '90': 0},
      'days': days,
      'real_time_lengths': realTimeLengthsFor(days),
      'skipped': [],
      'error': null,
    };

/// What a current server answers for an encrypted trip without geometry
/// (D3, D4): 200, the full trip pending with its days known.
Map<String, dynamic> pendingPlanJson(
        {Map<String, dynamic> quota = quotaOne}) =>
    {...planJson(quota: quota), ...pendingScope(3)};

/// What the server answers for an encrypted trip it won't ask consent for
/// (no video left, or unavailable): 200 with an empty plan.
Map<String, dynamic> emptyPlanJson(
        {bool available = true, Map<String, dynamic> quota = quotaNone}) =>
    {
      ...planJson(available: available, quota: quota),
      'legs': 0,
      'clip_counts': {'10': 0, '30': 0, '60': 0, '90': 0},
      'days': 0,
      'real_time_lengths': realTimeLengthsFor(0),
    };

Map<String, dynamic> consent409With(
        {Map<String, dynamic> quota = quotaOne, bool available = true}) =>
    {
      'detail': {
        ...(consent409['detail'] as Map),
        'quota': quota,
        'available': available,
      }
    };

final consent409 = {
  'detail': {
    'code': 'consent_required',
    'message': 'This trip is encrypted.',
    'consent_required': [7, 8],
  }
};

// Activity 7's track is already merged and decrypted. 8's polyline is
// deferred by /meta (null); its stored geometry says it has no track, only
// encrypted endpoints.
const track7 = '_p~iF~ps|U_ulLnnqC_mqNvxq`@';
List<Map<String, dynamic>> activities() => [
      {
        'id': 7,
        'map': {'summary_polyline': track7},
      },
      {
        'id': 8,
        'map': {'summary_polyline': null},
        'start_latlng': null,
        'end_latlng': null,
        'start_latlng_enc': 'v1.a.b',
        'end_latlng_enc': 'v1.c.d',
      },
    ];

Future<String?> fakeReveal(String? v) async => switch (v) {
      'v1.a.b' => '[48.85, 2.35]',
      'v1.c.d' => '[48.86, 2.36]',
      'v1.track.enc' => track7,
      _ => v,
    };

/// What `GET …/activities/8/track` returns for the trackless activity 8.
Map<String, dynamic> stored8() => {
      'id': 8,
      'map': {'summary_polyline': null},
      'start_latlng': null,
      'end_latlng': null,
      'start_latlng_enc': 'v1.a.b',
      'end_latlng_enc': 'v1.c.d',
    };

/// Records the ids fetched; serves [stored] (activity 8 by default).
TrackFetcher fakeFetch(List<int> fetched,
        [Map<int, Map<String, dynamic>>? stored]) =>
    (id) async {
      fetched.add(id);
      return (stored ?? {8: stored8()})[id];
    };

void main() {
  group('encodePolyline', () {
    test('round-trips through decodePolyline, negatives included', () {
      final pts = [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)];
      // The reference example from Google's polyline docs.
      expect(encodePolyline(pts), '_p~iF~ps|U_ulLnnqC_mqNvxq`@');
      final back = decodePolyline(encodePolyline([(-33.9, 151.2), (51.5, -0.1)]));
      expect(back.map((p) => (p.lat, p.lon)).toList(),
          [(-33.9, 151.2), (51.5, -0.1)]);
    });
  });

  group('buildConsentGeometry', () {
    test('sends the merged track; a stored geometry with no track sends the '
        'decrypted endpoints as a 2-point line', () async {
      final fetched = <int>[];
      final progress = <int>[];
      final r = await buildConsentGeometry([7, 8], activities(),
          fetchTrack: fakeFetch(fetched),
          reveal: fakeReveal,
          onProgress: progress.add);
      expect(r.missing, isEmpty);
      expect(r.fetchFailed, isFalse);
      expect(fetched, [8], reason: "7's track is already merged");
      expect(r.geometry[7], track7);
      final line = decodePolyline(r.geometry[8]!);
      expect(line.map((p) => (p.lat, p.lon)).toList(),
          [(48.85, 2.35), (48.86, 2.36)]);
      expect(progress, [1, 2]);
    });

    test('a track /meta deferred is fetched and decrypted, not replaced by '
        'its endpoints', () async {
      final fetched = <int>[];
      final r = await buildConsentGeometry([8], activities(),
          fetchTrack: fakeFetch(fetched, {
            8: {
              ...stored8(),
              'map': {'summary_polyline': 'v1.track.enc'},
            },
          }),
          reveal: fakeReveal);
      expect(fetched, [8]);
      expect(r.missing, isEmpty);
      expect(r.geometry[8], track7);
      expect(decodePolyline(r.geometry[8]!), hasLength(3));
    });

    test('a fetched track that stays ciphertext is missing, not 2 points',
        () async {
      final r = await buildConsentGeometry([8], activities(),
          fetchTrack: fakeFetch([], {
            8: {
              ...stored8(),
              'map': {'summary_polyline': 'v1.other.key'},
            },
          }),
          reveal: fakeReveal);
      expect(r.geometry, isEmpty);
      expect(r.missing, [8]);
    });

    test('an activity still encrypted on this device is missing', () async {
      final fetched = <int>[];
      final r = await buildConsentGeometry(
        [7, 9],
        [
          {
            'id': 7,
            'map': {'summary_polyline': 'v1.locked.cipher'},
          },
        ],
        fetchTrack: fakeFetch(fetched, {}),
        reveal: (v) async => v, // locked: reveal is the identity
      );
      expect(fetched, [9]);
      expect(r.geometry, isEmpty);
      expect(r.missing, [7, 9]);
    });

    test('a failed fetch stops there and says so', () async {
      final fetched = <int>[];
      final r = await buildConsentGeometry(
        [8, 10],
        activities(),
        fetchTrack: (id) async {
          fetched.add(id);
          throw Exception('offline');
        },
        reveal: fakeReveal,
      );
      expect(r.fetchFailed, isTrue);
      expect(fetched, [8]);
    });
  });

  group('VideoRequestNotifier', () {
    late List<http.Request> sent;

    VideoRequestNotifier notifier(
        Future<http.Response> Function(http.Request) handler,
        {FieldRevealer reveal = fakeReveal, TrackFetcher? fetchTrack}) {
      sent = [];
      final client = ApiClient(httpClient: MockClient((req) async {
        sent.add(req);
        return handler(req);
      }))
        ..setToken('jwt');
      return VideoRequestNotifier(
        ref: const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner'),
        activities: activities,
        client: client,
        reveal: reveal,
        fetchTrack: fetchTrack ?? fakeFetch([]),
      );
    }

    Map<String, dynamic> body(http.Request r) =>
        jsonDecode(r.body) as Map<String, dynamic>;

    test('plan ready: picks the tallest allowed resolution', () async {
      final n = notifier((_) async => _json(200, planJson()));
      await n.loadPlan();
      expect(n.phase, VideoRequestPhase.ready);
      expect(n.height, 720);
      expect(n.plan!.fullTrip.clipCounts, {10: 1, 30: 2, 60: 3, 90: 3});
      expect(n.plan!.quota.remaining, 1);
      expect(sent.single.url.path, '/api/projects/Trip/video/plan');
      expect(body(sent.single).containsKey('decrypted_geometry'), isFalse);
    });

    test('plan says unavailable', () async {
      final n = notifier((_) async => _json(200, planJson(available: false)));
      await n.loadPlan();
      expect(n.phase, VideoRequestPhase.unavailable);
      expect(n.canSubmit, isFalse);
    });

    /// An encrypted trip on a current server (VIDEO_PLAN_ONCE_PLAN D3): the
    /// plan is pending and never 409; a create or preview without geometry
    /// is.
    Future<http.Response> encryptedTrip(http.Request req) async {
      if (req.url.path.endsWith('/plan')) {
        return _json(
            200,
            body(req).containsKey('decrypted_geometry')
                ? planJson()
                : pendingPlanJson());
      }
      return body(req).containsKey('decrypted_geometry')
          ? _json(201, {'job_id': 5})
          : _json(409, consent409);
    }

    test('an encrypted trip: no consent at open; the 409 of Create asks and '
        'sends nothing until accepted, then creates', () async {
      final n = notifier(encryptedTrip);
      await n.loadPlan();
      expect(n.phase, VideoRequestPhase.ready);
      expect(n.legs, 0, reason: 'pending (D4)');
      expect(n.days, 3, reason: 'known from dates alone (D4)');
      expect(n.canRealTime, isTrue);
      expect(n.canSubmit, isTrue);

      await n.submit();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      expect(n.consentIds, [7, 8]);
      expect(sent, hasLength(2));
      expect(sent.where((r) => body(r).containsKey('decrypted_geometry')),
          isEmpty);

      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.started);
      expect(n.jobId, 5);
      expect(sent, hasLength(3), reason: 'nothing planned after Create (D6)');
      expect(sent.last.url.path, '/api/projects/Trip/video');
      final geometry = body(sent.last)['decrypted_geometry'] as Map;
      expect(geometry.keys, unorderedEquals(['7', '8']));
      expect(geometry['7'], track7);
    });

    test("declining Create's consent returns to ready with the settings "
        'intact, and sends nothing more (D7)', () async {
      final n = notifier(encryptedTrip);
      await n.loadPlan();
      n.setLength(30);
      n.setCamera('overview');
      n.setRealTime(true);
      await n.submit();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      n.declineConsent();
      expect(n.phase, VideoRequestPhase.ready);
      expect((n.lengthS, n.camera, n.realTime), (30, 'overview', true));
      expect(n.canSubmit, isTrue);
      expect(sent, hasLength(2));
      expect(sent.where((r) => body(r).containsKey('decrypted_geometry')),
          isEmpty);

      // Asking again asks again.
      await n.submit();
      expect(n.phase, VideoRequestPhase.consentNeeded);
    });

    test('accept with an undecryptable activity sends nothing', () async {
      final n = notifier(encryptedTrip,
          reveal: (v) async => v); // locked: reveal is the identity
      await n.loadPlan();
      await n.submit();
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.error);
      expect(sent, hasLength(2));
      expect(sent.where((r) => body(r).containsKey('decrypted_geometry')),
          isEmpty);
    });

    test("a plan's 409, from an older server, is a plan error: no consent "
        'is asked (D8)', () async {
      final n = notifier((_) async => _json(409, consent409));
      await n.loadPlan();
      expect(n.phase, VideoRequestPhase.error);
      expect(n.errorMessage, 'Could not plan the video. Please try again.');
      expect(n.consentIds, isEmpty);
      expect(sent, hasLength(1));
    });

    test('409 on create: consent then the create is resent with geometry',
        () async {
      final n = notifier((req) async {
        if (req.url.path.endsWith('/plan')) return _json(200, planJson());
        return body(req).containsKey('decrypted_geometry')
            ? _json(201, {'job_id': 5})
            : _json(409, consent409);
      });
      await n.loadPlan();
      await n.submit();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.started);
      expect(n.jobId, 5);
      expect(sent.last.url.path, '/api/projects/Trip/video');
      expect(body(sent.last)['length_s'], 60);
      expect(body(sent.last)['height'], 720);
    });

    test('402 on create keeps the refusal for the upgrade message', () async {
      final n = notifier((req) async {
        if (req.url.path.endsWith('/plan')) return _json(200, planJson());
        return _json(402, {
          'detail': 'Your plan includes 1 video per month. Upgrade to make more.',
          'code': 'quota_exceeded',
          'resource': 'videos',
          'plan': 'free',
          'limit': 1,
          'used': 1,
          'needed': 2,
        });
      });
      await n.loadPlan();
      await n.submit();
      expect(n.phase, VideoRequestPhase.quotaExceeded);
      expect(n.quotaError!.resource, 'videos');
      expect(n.canSubmit, isFalse);
    });

    test('a refused resolution is cleared by picking another', () async {
      final n = notifier((req) async {
        if (req.url.path.endsWith('/plan')) return _json(200, planJson());
        return _json(402, {
          'detail': 'Your plan makes videos up to 720p. Upgrade for 1080p.',
          'code': 'quota_exceeded',
          'resource': 'video_height',
          'plan': 'free',
          'limit': 720,
          'used': 720,
          'needed': 1080,
        });
      });
      await n.loadPlan();
      n.setHeight(1080);
      await n.submit();
      expect(n.phase, VideoRequestPhase.quotaExceeded);
      n.setHeight(720);
      expect(n.phase, VideoRequestPhase.ready);
      expect(n.quotaError, isNull);
    });

    test('503 on create is the unavailable state', () async {
      final n = notifier((req) async {
        if (req.url.path.endsWith('/plan')) return _json(200, planJson());
        return _json(503, {'detail': 'Video rendering is not available right now'});
      });
      await n.loadPlan();
      await n.submit();
      expect(n.phase, VideoRequestPhase.unavailable);
    });

    test('without an injected fetcher the track comes from the per-activity '
        'endpoint, then goes out decrypted', () async {
      sent = [];
      final client = ApiClient(httpClient: MockClient((req) async {
        sent.add(req);
        if (req.method == 'GET') {
          return _json(200, {
            ...stored8(),
            'map': {'summary_polyline': 'v1.track.enc'},
          });
        }
        return encryptedTrip(req);
      }))
        ..setToken('jwt');
      final n = VideoRequestNotifier(
        ref: const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner'),
        activities: activities,
        client: client,
        reveal: fakeReveal,
      );
      await n.loadPlan();
      await n.submit();
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.started);
      expect(sent[2].method, 'GET');
      expect(sent[2].url.path, '/api/projects/Trip/activities/8/track');
      final geometry = body(sent.last)['decrypted_geometry'] as Map;
      expect(geometry['8'], track7);
    });

    test('a failed track fetch sends nothing and says so', () async {
      final n = notifier(encryptedTrip,
          fetchTrack: (_) async => throw Exception('offline'));
      await n.loadPlan();
      await n.submit();
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.error);
      expect(n.errorMessage, contains("Couldn't load this trip's encrypted"));
      expect(n.consentProgress, isNull);
      expect(sent, hasLength(2));
    });

    test('disposed while fetching tracks: the create is never sent', () async {
      final gate = Completer<Map<String, dynamic>?>();
      final n = notifier((req) async {
        if (req.url.path.endsWith('/plan')) return _json(200, planJson());
        return body(req).containsKey('decrypted_geometry')
            ? _json(201, {'job_id': 5})
            : _json(409, consent409);
      }, fetchTrack: (_) => gate.future);
      await n.loadPlan();
      await n.submit();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      final accepting = n.acceptConsent();
      await Future<void>.delayed(Duration.zero);
      expect(n.consentProgress, 1, reason: '7 needs no fetch');
      n.dispose();
      gate.complete(stored8());
      await accepting;
      expect(sent.where((r) => r.url.path == '/api/projects/Trip/video'),
          hasLength(1), reason: 'only the create the 409 answered');
    });

    group('refused early (F-b)', () {
      late List<int> fetched;

      VideoRequestNotifier refusing(
          Future<http.Response> Function(http.Request) handler) {
        fetched = [];
        return notifier((req) async {
          expect(body(req).containsKey('decrypted_geometry'), isFalse,
              reason: 'no decrypted geometry may leave the device');
          return handler(req);
        }, fetchTrack: fakeFetch(fetched));
      }

      test('no video left on an encrypted trip: no consent, nothing fetched '
          'or sent, cannot create', () async {
        final n = refusing((_) async => _json(200, emptyPlanJson()));
        await n.loadPlan();
        expect(n.phase, VideoRequestPhase.noneLeft);
        expect(n.quota!.remaining, 0);
        expect(n.consentIds, isEmpty);
        expect(n.canSubmit, isFalse);
        await n.submit();
        expect(sent, hasLength(1), reason: 'submit sends nothing');
        expect(fetched, isEmpty);
      });

      test("a create's 409 whose quota is used up does not ask for consent",
          () async {
        final n = refusing((req) async => req.url.path.endsWith('/plan')
            ? _json(200, pendingPlanJson())
            : _json(409, consent409With(quota: quotaNone)));
        await n.loadPlan();
        await n.submit();
        expect(n.phase, VideoRequestPhase.noneLeft);
        expect(n.canSubmit, isFalse);
        expect(n.consentIds, isEmpty);
        expect(fetched, isEmpty);
        expect(sent, hasLength(2));
      });

      test("a create's 409 that says unavailable does not ask for consent",
          () async {
        final n = refusing((req) async => req.url.path.endsWith('/plan')
            ? _json(200, pendingPlanJson())
            : _json(409, consent409With(available: false)));
        await n.loadPlan();
        await n.submit();
        expect(n.phase, VideoRequestPhase.unavailable);
        expect(n.consentIds, isEmpty);
        expect(n.canSubmit, isFalse);
        expect(fetched, isEmpty);
      });

      test('unavailable on an encrypted trip: nothing fetched or sent',
          () async {
        final n = refusing((_) async =>
            _json(200, emptyPlanJson(available: false, quota: quotaOne)));
        await n.loadPlan();
        expect(n.phase, VideoRequestPhase.unavailable);
        expect(n.canSubmit, isFalse);
        expect(fetched, isEmpty);
      });
    });

    test('unlimited quota: plan, consent and create as before', () async {
      final n = notifier((req) async {
        if (req.url.path.endsWith('/plan')) {
          return _json(200, pendingPlanJson(quota: quotaUnlimited));
        }
        return body(req).containsKey('decrypted_geometry')
            ? _json(201, {'job_id': 9})
            : _json(409, consent409With(quota: quotaUnlimited));
      });
      await n.loadPlan();
      expect(n.phase, VideoRequestPhase.ready);
      expect(n.quota!.unlimited, isTrue);
      expect(n.canSubmit, isTrue);
      await n.submit();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.started);
      expect(n.jobId, 9);
    });

    test('422 shows the server detail', () async {
      final n = notifier((_) async =>
          _json(422, {'detail': 'Nothing in this trip can be animated'}));
      await n.loadPlan();
      expect(n.phase, VideoRequestPhase.error);
      expect(n.errorMessage, 'Nothing in this trip can be animated');
    });

    group('camera (#518 D1)', () {
      Future<http.Response> ok(http.Request req) async =>
          req.url.path.endsWith('/plan')
              ? _json(200, planJson())
              : _json(201, {'job_id': 3});

      test('the default sends "variable" on the plan and the create',
          () async {
        final n = notifier(ok);
        await n.loadPlan();
        await n.submit();
        expect(sent, hasLength(2));
        expect(body(sent.first)['camera'], 'variable');
        expect(body(sent.last)['camera'], 'variable');
      });

      for (final (choice, zoomOut, camera) in [
        ('variable', true, 'variable'),
        ('overview', true, 'overview'),
        ('fixed', true, 'fixed'),
        ('fixed', false, 'fixed_strict'),
      ]) {
        test('$choice with zoom-out $zoomOut sends "$camera"', () async {
          final n = notifier(ok);
          await n.loadPlan();
          n.setCamera(choice);
          n.setFixedZoomOut(zoomOut);
          expect(n.camera, camera);
          await n.submit();
          expect(sent.last.url.path, '/api/projects/Trip/video');
          expect(body(sent.last)['camera'], camera);
        });
      }

      test('the zoom-out switch only matters with Fixed zoom', () {
        final n = notifier(ok);
        n.setFixedZoomOut(false);
        n.setCamera('overview');
        expect(n.camera, 'overview');
        n.setCamera('variable');
        expect(n.camera, 'variable');
      });

      test("the choice survives a preview's consent round-trip on plan, "
          'preview and create', () async {
        final n = notifier((req) async {
          final path = req.url.path;
          if (path.endsWith('/plan')) return _json(200, planJson());
          if (path.endsWith('/video/preview')) {
            // Refused once consented, so nothing is polled.
            return body(req).containsKey('decrypted_geometry')
                ? _json(422, {'detail': 'No preview'})
                : _json(409, consent409);
          }
          return _json(201, {'job_id': 4});
        });
        n.setCamera('fixed');
        n.setFixedZoomOut(false);
        await n.loadPlan();
        await n.preview();
        expect(n.phase, VideoRequestPhase.consentNeeded);
        await n.acceptConsent();
        expect(n.phase, VideoRequestPhase.ready);
        await n.submit();
        expect(n.phase, VideoRequestPhase.started);
        final posts = sent.where((r) => r.method == 'POST').toList();
        expect(posts.map((r) => r.url.path.split('/').last),
            ['plan', 'preview', 'plan', 'preview', 'video']);
        for (final r in posts) {
          expect(body(r)['camera'], 'fixed_strict');
        }
      });

      test('the choice survives a consent asked on create', () async {
        final n = notifier((req) async {
          if (req.url.path.endsWith('/plan')) return _json(200, planJson());
          return body(req).containsKey('decrypted_geometry')
              ? _json(201, {'job_id': 6})
              : _json(409, consent409);
        });
        await n.loadPlan();
        n.setCamera('overview');
        await n.submit();
        expect(n.phase, VideoRequestPhase.consentNeeded);
        await n.acceptConsent();
        expect(n.phase, VideoRequestPhase.started);
        expect(body(sent.last)['camera'], 'overview');
        expect(body(sent.last).containsKey('decrypted_geometry'), isTrue);
      });
    });
  });

  group('preview (#519 U4)', () {
    late List<http.Request> sent;
    late DateTime t;
    final webp = Uint8List.fromList([82, 73, 70, 70, 1, 2, 3]);

    Map<String, dynamic> body(http.Request r) =>
        jsonDecode(r.body) as Map<String, dynamic>;

    bool isPreviewCreate(http.Request r) =>
        r.method == 'POST' && r.url.path == '/api/projects/Trip/video/preview';

    /// A notifier on a fake clock: every poll wait moves [t] on by the wait.
    VideoRequestNotifier notifier(
        Future<http.Response> Function(http.Request) handler,
        {ProjectRef ref = const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner')}) {
      sent = [];
      t = DateTime.utc(2026, 9, 30, 12);
      final client = ApiClient(httpClient: MockClient((req) async {
        sent.add(req);
        return handler(req);
      }))
        ..setToken('jwt');
      return VideoRequestNotifier(
        ref: ref,
        activities: activities,
        client: client,
        reveal: fakeReveal,
        fetchTrack: fakeFetch([]),
        now: () => t,
        wait: (d) async => t = t.add(d),
      );
    }

    /// Serves the plan, preview 9 whose status is [status] at the fake
    /// clock's time, its bytes, and video 40. When [encrypted], a preview or
    /// video without geometry asks consent; the plan never does
    /// (VIDEO_PLAN_ONCE_PLAN D3).
    Future<http.Response> Function(http.Request) server(
      String Function(DateTime at) status, {
      bool encrypted = false,
      List<int> resolutions = const [720],
    }) =>
        (req) async {
          final path = req.url.path;
          if (req.method == 'POST' &&
              encrypted &&
              !path.endsWith('/plan') &&
              !body(req).containsKey('decrypted_geometry')) {
            return _json(409, consent409);
          }
          if (path.endsWith('/plan')) {
            return _json(200, {...planJson(), 'resolutions': resolutions});
          }
          if (path.endsWith('/video/preview')) return _json(201, {'job_id': 9});
          if (path.endsWith('/video/preview/9/bytes')) {
            return http.Response.bytes(webp, 200,
                headers: {'content-type': 'image/webp'});
          }
          if (path.endsWith('/video/preview/9')) {
            return _json(200, {'status': status(t), 'progress': 0});
          }
          if (path.endsWith('/video')) return _json(201, {'job_id': 40});
          return _json(404, {'detail': 'Not found'});
        };

    /// pending for [pending], then running for [running], then done.
    String Function(DateTime) timed(DateTime start,
            {Duration pending = const Duration(seconds: 4),
            Duration running = const Duration(seconds: 4)}) =>
        (at) {
          final d = at.difference(start);
          if (d < pending) return 'pending';
          if (d < pending + running) return 'running';
          return 'done';
        };

    test('the request carries the length, camera, resolution, no owner (#681) and the '
        'consented geometry; the result is fetched', () async {
      late DateTime start;
      final n = notifier(
          server((at) => timed(start)(at),
              encrypted: true, resolutions: const [720, 1080]),
          ref: const ProjectRef(id: 'Trip', name: 'Trip', ownerId: 5, role: 'editor'));
      start = t;
      await n.loadPlan();
      expect(n.phase, VideoRequestPhase.ready);
      n.setLength(30);
      n.setCamera('fixed');
      n.setFixedZoomOut(false);
      n.setHeight(720);

      await n.preview();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.ready);

      final create = sent.lastWhere(isPreviewCreate);
      expect(create.url.queryParameters.containsKey('owner'), isFalse);
      expect(body(create)['length_s'], 30);
      expect(body(create)['camera'], 'fixed_strict');
      expect(body(create)['height'], 720);
      expect((body(create)['decrypted_geometry'] as Map).keys,
          unorderedEquals(['7', '8']));
      final polls = sent.where((r) => r.method == 'GET').toList();
      expect(polls, isNotEmpty);
      for (final r in polls) {
        expect(r.url.path, startsWith('/api/projects/Trip/video/preview/9'));
        expect(r.url.queryParameters.containsKey('owner'), isFalse);
      }
      expect(polls.last.url.path, '/api/projects/Trip/video/preview/9/bytes');
      expect(n.previewPhase, VideoPreviewPhase.done);
      expect(n.previewBytes, webp);
      expect(n.previewOutOfDate, isFalse);
    });

    test('pending, then running, then done', () async {
      late DateTime start;
      final n = notifier(server((at) => timed(start)(at)));
      start = t;
      await n.loadPlan();
      final phases = <VideoPreviewPhase>[];
      n.addListener(() {
        if (phases.isEmpty || phases.last != n.previewPhase) {
          phases.add(n.previewPhase);
        }
      });
      await n.preview();
      expect(phases, [
        VideoPreviewPhase.requesting,
        VideoPreviewPhase.pending,
        VideoPreviewPhase.running,
        VideoPreviewPhase.done,
      ]);
    });

    test('gives up after 10 min waiting for a worker, not before', () async {
      final n = notifier(server((_) => 'pending'));
      await n.loadPlan();
      final start = t;
      await n.preview();
      expect(n.previewPhase, VideoPreviewPhase.busy);
      final waited = t.difference(start);
      expect(waited, greaterThan(kPreviewPendingDeadline));
      expect(waited, lessThanOrEqualTo(
          kPreviewPendingDeadline + kPreviewPollInterval));
      final polls = sent.where((r) => r.method == 'GET').length;
      await Future<void>.delayed(Duration.zero);
      expect(sent.where((r) => r.method == 'GET'), hasLength(polls),
          reason: 'polling stops');
      expect(n.canPreview, isTrue);
    });

    test('gives up 6 min into a render, past the server job timeout',
        () async {
      late DateTime start;
      final n = notifier(server((at) =>
          timed(start, running: const Duration(hours: 1))(at)));
      start = t;
      await n.loadPlan();
      await n.preview();
      expect(n.previewPhase, VideoPreviewPhase.tooLong);
      final rendering = t.difference(start) - const Duration(seconds: 4);
      expect(rendering, greaterThan(kPreviewRunningDeadline));
      expect(rendering, greaterThan(const Duration(seconds: 300)));
    });

    test('a slow render that succeeds at 5.5 min is shown', () async {
      late DateTime start;
      final n = notifier(server((at) => timed(start,
          pending: const Duration(minutes: 9),
          running: const Duration(minutes: 5, seconds: 30))(at)));
      start = t;
      await n.loadPlan();
      await n.preview();
      expect(n.previewPhase, VideoPreviewPhase.done);
      expect(n.previewBytes, webp);
    });

    test('a failed preview says so; an expired one is no preview', () async {
      var status = 'failed';
      final n = notifier(server((_) => status));
      await n.loadPlan();
      await n.preview();
      expect(n.previewPhase, VideoPreviewPhase.failed);
      expect(n.previewBytes, isNull);

      status = 'expired';
      await n.preview();
      expect(n.previewPhase, VideoPreviewPhase.idle);
      expect(n.previewBytes, isNull);
    });

    test('changing the length, camera or resolution makes it out of date',
        () async {
      final n = notifier(
          server((_) => 'done', resolutions: const [720, 1080]));
      await n.loadPlan();
      expect(n.height, 1080);
      await n.preview();
      expect(n.previewOutOfDate, isFalse);

      n.setLength(90);
      expect(n.previewOutOfDate, isTrue);
      n.setLength(60);
      expect(n.previewOutOfDate, isFalse);

      n.setCamera('overview');
      expect(n.previewOutOfDate, isTrue);
      n.setCamera('variable');
      expect(n.previewOutOfDate, isFalse);

      n.setHeight(720);
      expect(n.previewOutOfDate, isTrue);

      await n.preview();
      expect(n.previewOutOfDate, isFalse);
      expect(body(sent.lastWhere(isPreviewCreate))['height'], 720);
    });

    test('429 keeps the wait from the body; 503 is unavailable', () async {
      var answer = _json(429, {
        'detail': {
          'code': 'preview_rate_limited',
          'message': 'You can make 10 previews an hour.',
          'limit': 10,
          'retry_after_s': 125,
        }
      });
      final n = notifier((req) async =>
          req.url.path.endsWith('/plan') ? _json(200, planJson()) : answer);
      await n.loadPlan();
      await n.preview();
      expect(n.previewPhase, VideoPreviewPhase.rateLimited);
      expect(n.previewRetryAfterS, 125);
      expect(n.phase, VideoRequestPhase.ready);

      answer = _json(503, {'detail': 'Previews are not available right now'});
      await n.preview();
      expect(n.previewPhase, VideoPreviewPhase.unavailable);
      expect(n.phase, VideoRequestPhase.ready);
      expect(n.canSubmit, isTrue, reason: 'the video can still be made');
    });

    test("a preview's 409 asks consent even with no video left, then "
        'retries; the video reuses that consent', () async {
      final n = notifier((req) async {
        final path = req.url.path;
        if (path.endsWith('/plan')) return _json(200, planJson());
        if (path.endsWith('/video/preview')) {
          return body(req).containsKey('decrypted_geometry')
              ? _json(201, {'job_id': 9})
              : _json(409, {
                  'detail': {
                    ...(consent409With(quota: quotaNone)['detail'] as Map),
                    'previews_left': 4,
                  }
                });
        }
        if (path.endsWith('/bytes')) return http.Response.bytes(webp, 200);
        if (path.endsWith('/video/preview/9')) {
          return _json(200, {'status': 'done'});
        }
        return body(req).containsKey('decrypted_geometry')
            ? _json(201, {'job_id': 41})
            : _json(409, consent409);
      });
      await n.loadPlan();
      await n.preview();
      expect(n.phase, VideoRequestPhase.consentNeeded,
          reason: 'previews are free: a used-up month does not stop them');
      await n.acceptConsent();
      expect(n.previewPhase, VideoPreviewPhase.done);
      expect(n.phase, VideoRequestPhase.ready);
      expect(sent.where(isPreviewCreate), hasLength(2));

      await n.submit();
      expect(n.phase, VideoRequestPhase.started);
      expect(n.jobId, 41);
      expect(sent.where((r) => r.url.path == '/api/projects/Trip/video'),
          hasLength(1),
          reason: 'the video carried the geometry the first time');
    });

    test("declining a preview's consent keeps the dialog's options", () async {
      final n = notifier((req) async => req.url.path.endsWith('/plan')
          ? _json(200, planJson())
          : _json(409, consent409));
      await n.loadPlan();
      await n.preview();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      n.declineConsent();
      expect(n.phase, VideoRequestPhase.ready);
      expect(n.previewPhase, VideoPreviewPhase.idle);
      expect(sent.where((r) => r.body.contains('decrypted_geometry')), isEmpty);
    });

    group('when no video can be made (F-a)', () {
      final quota402 = _json(402, {
        'detail': 'Your plan includes 1 video per month. Upgrade to make more.',
        'code': 'quota_exceeded',
        'resource': 'videos',
        'plan': 'free',
        'limit': 1,
        'used': 1,
        'needed': 2,
      });

      /// Serves [plan], or [consentedPlan] for a plan carrying geometry; a
      /// preview asks consent without geometry (when [encrypted]) and is
      /// done at once; the video answers [video].
      Future<http.Response> Function(http.Request) previewServer(
              Map<String, dynamic> plan,
              {bool encrypted = false,
              http.Response? consentedPlan,
              http.Response? video}) =>
          (req) async {
            final path = req.url.path;
            if (path.endsWith('/plan')) {
              return consentedPlan != null &&
                      body(req).containsKey('decrypted_geometry')
                  ? consentedPlan
                  : _json(200, plan);
            }
            if (path.endsWith('/video/preview')) {
              return encrypted && !body(req).containsKey('decrypted_geometry')
                  ? _json(409, {
                      'detail': {
                        ...(consent409With(quota: quotaNone)['detail'] as Map),
                        'previews_left': 4,
                      }
                    })
                  : _json(201, {'job_id': 9});
            }
            if (path.endsWith('/bytes')) return http.Response.bytes(webp, 200);
            if (path.endsWith('/video/preview/9')) {
              return _json(200, {'status': 'done'});
            }
            return video ?? _json(201, {'job_id': 40});
          };

      for (final (name, plan, phase) in [
        ('no video left', emptyPlanJson(), VideoRequestPhase.noneLeft),
        (
          'video rendering unavailable',
          planJson(available: false),
          VideoRequestPhase.unavailable
        ),
      ]) {
        test('$name: a preview can still be made, the video cannot',
            () async {
          final n = notifier(previewServer(plan));
          await n.loadPlan();
          expect(n.phase, phase);
          expect(n.canSubmit, isFalse);
          expect(n.canPreview, isTrue);
          await n.preview();
          expect(n.previewPhase, VideoPreviewPhase.done);
          expect(n.previewBytes, webp);
          expect(n.phase, phase);
          expect(n.canSubmit, isFalse);
        });
      }

      Future<VideoRequestNotifier> quotaExceeded(
          {http.Response? consentedPlan}) async {
        final n = notifier(previewServer(planJson(),
            encrypted: true, consentedPlan: consentedPlan, video: quota402));
        await n.loadPlan();
        await n.submit();
        expect(n.phase, VideoRequestPhase.quotaExceeded);
        return n;
      }

      Future<VideoRequestNotifier> noneLeft(
          {http.Response? consentedPlan}) async {
        final n = notifier(previewServer(emptyPlanJson(),
            encrypted: true, consentedPlan: consentedPlan));
        await n.loadPlan();
        expect(n.phase, VideoRequestPhase.noneLeft);
        return n;
      }

      /// Rendering unavailable on an encrypted trip: the server plans it
      /// without asking consent, so the plan is empty.
      Future<VideoRequestNotifier> unavailable(
          {http.Response? consentedPlan}) async {
        final n = notifier(previewServer(
            emptyPlanJson(available: false, quota: quotaOne),
            encrypted: true,
            consentedPlan: consentedPlan));
        await n.loadPlan();
        expect(n.phase, VideoRequestPhase.unavailable);
        return n;
      }

      for (final (name, make, phase, consented) in [
        (
          'quotaExceeded',
          quotaExceeded,
          VideoRequestPhase.quotaExceeded,
          planJson(quota: quotaNone)
        ),
        ('noneLeft', noneLeft, VideoRequestPhase.noneLeft,
            planJson(quota: quotaNone)),
        ('unavailable', unavailable, VideoRequestPhase.unavailable,
            planJson(available: false)),
      ]) {
        test("$name: accepting a preview's consent reloads the plan with the "
            'geometry, keeps the phase, then previews (F2-1)', () async {
          final n = await make(
              consentedPlan: _json(200, {
            ...consented,
            'legs': 5,
            'clip_counts': {'30': 4, '60': 5, '90': 5},
          }));
          await n.preview();
          expect(n.phase, VideoRequestPhase.consentNeeded);
          await n.acceptConsent();
          expect(n.plan!.fullTrip.legs, 5);
          expect(n.plan!.fullTrip.clipCounts, {30: 4, 60: 5, 90: 5});
          expect(n.phase, phase);
          expect(n.canSubmit, isFalse);
          expect(n.previewPhase, VideoPreviewPhase.done);
          final plans = sent
              .where((r) => r.url.path.endsWith('/plan'))
              .toList();
          expect(body(plans.last)['decrypted_geometry'], isNotNull);
          final preview = sent.lastWhere(isPreviewCreate);
          expect(body(preview)['decrypted_geometry'],
              body(plans.last)['decrypted_geometry']);
          expect(sent.indexOf(plans.last), lessThan(sent.indexOf(preview)),
              reason: 'the plan is reloaded before the preview starts');
          if (phase == VideoRequestPhase.quotaExceeded) {
            expect(n.quotaError!.resource, 'videos');
          }
        });

        test("$name: a failed plan reload after a preview's consent keeps "
            'the previous plan and still previews (F2-1)', () async {
          final n = await make(
              consentedPlan: _json(500, {'detail': 'Server error'}));
          final before = n.plan;
          await n.preview();
          await n.acceptConsent();
          expect(
              sent.where((r) =>
                  r.url.path.endsWith('/plan') &&
                  body(r).containsKey('decrypted_geometry')),
              hasLength(1),
              reason: 'the reload was tried');
          expect(n.plan, same(before));
          expect(n.phase, phase);
          expect(n.errorMessage, isNull);
          expect(n.previewPhase, VideoPreviewPhase.done);
          expect(body(sent.lastWhere(isPreviewCreate))['decrypted_geometry'],
              isNotNull);
        });

        test("$name survives accepting a preview's consent (F1-1)", () async {
          final n = await make();
          await n.preview();
          expect(n.phase, VideoRequestPhase.consentNeeded);
          await n.acceptConsent();
          expect(n.previewPhase, VideoPreviewPhase.done);
          expect(n.phase, phase);
          expect(n.canSubmit, isFalse);
          if (phase == VideoRequestPhase.quotaExceeded) {
            expect(n.quotaError!.resource, 'videos');
          }
        });

        test("$name survives declining a preview's consent (F1-1)", () async {
          final n = await make();
          await n.preview();
          expect(n.phase, VideoRequestPhase.consentNeeded);
          n.declineConsent();
          expect(n.previewPhase, VideoPreviewPhase.idle);
          expect(n.phase, phase);
          expect(n.canSubmit, isFalse);
          expect(n.canPreview, isTrue);
          expect(sent.where((r) => r.body.contains('decrypted_geometry')),
              isEmpty);
        });
      }
    });

    test("a preview's 409 arriving while the video is being created leaves "
        'the phase to the video', () async {
      final previewGate = Completer<void>();
      final videoGate = Completer<void>();
      final n = notifier((req) async {
        final path = req.url.path;
        if (path.endsWith('/plan')) return _json(200, planJson());
        if (path.endsWith('/video/preview')) {
          await previewGate.future;
          return _json(409, consent409);
        }
        await videoGate.future;
        return _json(201, {'job_id': 40});
      });
      await n.loadPlan();
      final previewing = n.preview();
      await Future<void>.delayed(Duration.zero);
      final submitting = n.submit();
      expect(n.phase, VideoRequestPhase.submitting);
      previewGate.complete();
      await previewing;
      expect(n.phase, VideoRequestPhase.submitting);
      expect(n.previewPhase, VideoPreviewPhase.idle);
      videoGate.complete();
      await submitting;
      expect(n.phase, VideoRequestPhase.started);
    });

    test('disposed while waiting: polling stops', () async {
      final gate = Completer<void>();
      sent = [];
      final client = ApiClient(httpClient: MockClient((req) async {
        sent.add(req);
        if (req.url.path.endsWith('/plan')) return _json(200, planJson());
        if (req.url.path.endsWith('/video/preview')) {
          return _json(201, {'job_id': 9});
        }
        return _json(200, {'status': 'pending'});
      }))
        ..setToken('jwt');
      final n = VideoRequestNotifier(
        ref: const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner'),
        activities: activities,
        client: client,
        wait: (_) => gate.future,
      );
      await n.loadPlan();
      final running = n.preview();
      await Future<void>.delayed(Duration.zero);
      expect(n.previewPhase, VideoPreviewPhase.pending);
      n.dispose();
      gate.complete();
      await running;
      expect(sent.where((r) => r.method == 'GET'), isEmpty);
    });
  });

  group('length, real-time and selection (VIDEO_LENGTH_OPTIONS_PLAN U6)', () {
    late List<http.Request> sent;

    Map<String, dynamic> body(http.Request r) =>
        jsonDecode(r.body) as Map<String, dynamic>;

    bool isPlan(http.Request r) => r.url.path.endsWith('/video/plan');
    bool isCreate(http.Request r) => r.url.path == '/api/projects/Trip/video';
    bool isPreviewCreate(http.Request r) =>
        r.url.path == '/api/projects/Trip/video/preview';

    /// Activity 7 is on 2026-07-01, 8 on 2026-07-03; both encrypted.
    const selection = (days: {'2026-07-01'}, activityIds: {7});

    /// A plan of both scopes (VIDEO_PLAN_ONCE_PLAN D1): the full trip has
    /// [days] days whose real-time lengths are [lengths]; the selection has
    /// [selectionDays] days, one clip per length and 2 skipped items, or
    /// [selectionError].
    Map<String, dynamic> planWith(
            {int days = 3,
            Map<String, double?> lengths = const {},
            int selectionDays = 1,
            Map<String, dynamic>? selectionError}) =>
        {
          ...planJson(),
          'clip_counts': {'10': 1, '30': 2, '60': 3, '90': 3},
          'days': days,
          'real_time_lengths': {
            for (final s in [for (var k = 1; k <= 20; k++) k / 2])
              s.toStringAsFixed(1): null,
            '1.0': 10.0 + 3 * 1.0,
            ...lengths,
          },
          'selection': selectionError != null
              ? {...pendingScope(0), 'error': selectionError}
              : {
                  'legs': 1,
                  'clip_counts': {'10': 1, '30': 1, '60': 1, '90': 1},
                  'days': selectionDays,
                  'real_time_lengths': realTimeLengthsFor(selectionDays),
                  'skipped': [{}, {}],
                  'error': null,
                },
        };

    /// Serves [plan], with its `selection` only for a plan sent
    /// `selection_days`; previews done at once. When [encrypted], a create
    /// or preview without geometry for every encrypted activity in its scope
    /// (7 for a selection of 2026-07-01, else 7 and 8) is a 409 listing the
    /// missing ones, as the server's `_consent` does (D9); the plan never is
    /// (VIDEO_PLAN_ONCE_PLAN D3).
    Future<http.Response> Function(http.Request) server(
            {Map<String, dynamic>? plan, bool encrypted = false}) =>
        (req) async {
          final path = req.url.path;
          if (isPlan(req)) {
            final p = plan ?? planWith();
            return _json(200, {
              ...p,
              if (!body(req).containsKey('selection_days')) 'selection': null,
            });
          }
          if (req.method == 'POST' && encrypted) {
            final b = body(req);
            final scope = b['days'] == null ? ['7', '8'] : ['7'];
            final have = ((b['decrypted_geometry'] as Map?) ?? const {}).keys;
            final missing = [
              for (final id in scope)
                if (!have.contains(id)) int.parse(id),
            ];
            if (missing.isNotEmpty) {
              return _json(409, {
                'detail': {
                  ...(consent409['detail'] as Map),
                  'consent_required': missing,
                }
              });
            }
          }
          if (path.endsWith('/video/preview')) return _json(201, {'job_id': 9});
          if (path.endsWith('/video/preview/9/bytes')) {
            return http.Response.bytes([1, 2, 3], 200,
                headers: {'content-type': 'image/webp'});
          }
          if (path.endsWith('/video/preview/9')) {
            return _json(200, {'status': 'done'});
          }
          return _json(201, {'job_id': 40});
        };

    /// Every phase the notifier goes through.
    late List<VideoRequestPhase> phases;

    VideoRequestNotifier notifier(
        Future<http.Response> Function(http.Request) handler,
        {VideoSelection? selection, TrackFetcher? fetchTrack}) {
      sent = [];
      phases = [];
      final client = ApiClient(httpClient: MockClient((req) async {
        sent.add(req);
        return handler(req);
      }))
        ..setToken('jwt');
      late final VideoRequestNotifier n;
      n = VideoRequestNotifier(
        ref: const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner'),
        activities: activities,
        client: client,
        reveal: fakeReveal,
        fetchTrack: fetchTrack ?? fakeFetch([]),
        selection: selection,
        wait: (_) async {},
      )..addListener(() {
          if (phases.isEmpty || phases.last != n.phase) phases.add(n.phase);
        });
      return n;
    }

    const optionKeys = ['pacing', 'seconds_per_day', 'days'];

    test('by default no request carries pacing, seconds_per_day or days; '
        "the plan carries the selection's days", () async {
      final n = notifier(server(), selection: selection);
      await n.loadPlan();
      await n.preview();
      await n.submit();
      for (final r in [
        sent.firstWhere(isPlan),
        sent.firstWhere(isPreviewCreate),
        sent.firstWhere(isCreate),
      ]) {
        for (final k in optionKeys) {
          expect(body(r).containsKey(k), isFalse, reason: '${r.url} $k');
        }
      }
      expect(body(sent.firstWhere(isPlan))['selection_days'], ['2026-07-01']);
      expect(body(sent.firstWhere(isCreate)).containsKey('selection_days'),
          isFalse);
    });

    test('without a selection the plan carries no selection_days', () async {
      final n = notifier(server());
      await n.loadPlan();
      expect(body(sent.single).containsKey('selection_days'), isFalse);
      expect(n.plan!.selection, isNull);
    });

    test('10 s is offered and sent', () async {
      final n = notifier(server());
      await n.loadPlan();
      expect(kVideoLengths, [10, 30, 60, 90]);
      expect(n.plan!.fullTrip.clipCounts[10], 1);
      n.setLength(10);
      await n.submit();
      expect(body(sent.firstWhere(isCreate))['length_s'], 10);
    });

    test('real-time sends pacing and seconds_per_day, without re-planning',
        () async {
      final n = notifier(server(plan: planWith(lengths: {'1.5': 14.5})));
      await n.loadPlan();
      n.setRealTime(true);
      n.setSecondsPerDay(1.5);
      expect(sent.where(isPlan), hasLength(1));
      expect(n.videoLengthS, 14.5);
      await n.preview();
      await n.submit();
      for (final r in [
        sent.firstWhere(isPreviewCreate),
        sent.firstWhere(isCreate),
      ]) {
        expect(body(r)['pacing'], 'per_day');
        expect(body(r)['seconds_per_day'], 1.5);
        expect(body(r).containsKey('days'), isFalse);
      }
    });

    test('seconds per day only takes the 0.5 s steps from 0.5 to 10', () {
      final n = notifier(server());
      n.setSecondsPerDay(0.25);
      n.setSecondsPerDay(10.5);
      expect(n.secondsPerDay, 1.0);
      n.setSecondsPerDay(10.0);
      expect(n.secondsPerDay, 10.0);
    });

    test('selection only sends no plan: the first one had the sorted days as '
        'selection_days, never days; preview and create send days', () async {
      final n = notifier(server(),
          selection: (days: {'2026-07-03', '2026-07-01'}, activityIds: {7, 8}));
      await n.loadPlan();
      expect(n.canSelectOnly, isTrue);
      final plan = body(sent.single);
      expect(plan['selection_days'], ['2026-07-01', '2026-07-03']);
      expect(plan.containsKey('days'), isFalse);
      n.setSelectionOnly(true);
      expect(sent.where(isPlan), hasLength(1));
      await n.preview();
      await n.submit();
      expect(body(sent.firstWhere(isPreviewCreate))['days'],
          ['2026-07-01', '2026-07-03']);
      expect(body(sent.firstWhere(isCreate))['days'],
          ['2026-07-01', '2026-07-03']);
      expect(body(sent.firstWhere(isCreate)).containsKey('pacing'), isFalse);
    });

    test('without a selection "Selection only" cannot be chosen', () async {
      final n = notifier(server());
      await n.loadPlan();
      expect(n.canSelectOnly, isFalse);
      n.setSelectionOnly(true);
      expect(n.selectionOnly, isFalse);
      expect(sent.where(isPlan), hasLength(1));
    });

    test('real-time is unavailable on an undated trip, and turned off when '
        'a scope has no day axis', () async {
      final n = notifier(server(plan: planWith(selectionDays: 0)),
          selection: selection);
      await n.loadPlan();
      n.setRealTime(true);
      expect(n.realTime, isTrue);

      n.setSelectionOnly(true);
      expect(n.canRealTime, isFalse);
      expect(n.realTime, isFalse);
      n.setRealTime(true);
      expect(n.realTime, isFalse);
      expect(sent, hasLength(1));
    });

    test('a current server: switching scope, frame and faded sends nothing '
        'and never loads (VIDEO_PLAN_ONCE_PLAN D1, D2)', () async {
      final n = notifier(server(plan: {...planWith(), 'overview_options': true}),
          selection: selection);
      await n.loadPlan();
      expect(sent, hasLength(1));
      expect(phases.last, VideoRequestPhase.ready);
      final seen = phases.length;

      n.setCamera('overview');
      n.setSelectionOnly(true);
      expect(n.canOverviewOptions, isTrue);
      n.setOverviewFramingTrip(true);
      n.setOverviewFaded(true);
      n.setOverviewFaded(false);
      n.setOverviewFramingTrip(false);
      n.setSelectionOnly(false);
      n.setSelectionOnly(true);

      expect(sent, hasLength(1), reason: 'no request at all');
      expect(phases.skip(seen), isEmpty,
          reason: 'the phase never changed: no loading');
      expect(n.phase, VideoRequestPhase.ready);
    });

    test("the scope's figures switch with the toggle: clip counts, "
        'real-time length and skipped', () async {
      final n = notifier(server(plan: planWith(lengths: {'2.0': 30.0})),
          selection: selection);
      await n.loadPlan();
      n.setSecondsPerDay(2.0);
      n.setRealTime(true);

      expect(n.legs, 3);
      expect(n.clipCounts, {10: 1, 30: 2, 60: 3, 90: 3});
      expect(n.days, 3);
      expect(n.videoLengthS, 30.0);
      expect(n.skipped, 0);

      n.setSelectionOnly(true);
      expect(n.legs, 1);
      expect(n.clipCounts, {10: 1, 30: 1, 60: 1, 90: 1});
      expect(n.days, 1);
      expect(n.videoLengthS, realTimeLength(1, 2.0));
      expect(n.skipped, 2);

      n.setSelectionOnly(false);
      expect(n.clipCounts[30], 2);
      expect(n.videoLengthS, 30.0);
      expect(n.skipped, 0);
      expect(sent, hasLength(1));
    });

    test('a selection with an error: Create and Preview are off while it is '
        'chosen, and the full trip is still made (D5)', () async {
      final n = notifier(
          server(
              plan: planWith(selectionError: {
            'code': 'nothing_to_animate',
            'message': 'Nothing in the selected days can be animated',
          })),
          selection: selection);
      await n.loadPlan();
      expect(n.selectionError, isNull, reason: 'the full trip is chosen');
      expect(n.canSubmit, isTrue);

      n.setRealTime(true);
      n.setSelectionOnly(true);
      expect(n.selectionError!.code, 'nothing_to_animate');
      expect(n.selectionError!.message,
          'Nothing in the selected days can be animated');
      expect(n.realTime, isFalse, reason: 'the selection has no day');
      expect(n.canSubmit, isFalse);
      expect(n.canPreview, isFalse);
      await n.submit();
      await n.preview();
      expect(sent, hasLength(1), reason: 'nothing sent');

      n.setSelectionOnly(false);
      expect(n.selectionError, isNull);
      expect(n.canSubmit, isTrue);
      expect(n.canPreview, isTrue);
      await n.submit();
      expect(n.phase, VideoRequestPhase.started);
      expect(body(sent.last).containsKey('days'), isFalse);
    });

    test('a real-time length over the maximum makes nothing', () async {
      final n = notifier(server(plan: planWith(lengths: {'2.0': null})));
      await n.loadPlan();
      n.setRealTime(true);
      n.setSecondsPerDay(2.0);
      expect(n.videoLengthS, isNull);
      expect(n.canSubmit, isFalse);
      expect(n.canPreview, isFalse);
      await n.submit();
      await n.preview();
      expect(sent.where((r) => !isPlan(r)), isEmpty);
    });

    test("a 422 video_too_long shows the server's message", () async {
      final n = notifier((req) async => isPlan(req)
          ? _json(200, planWith())
          : _json(422, {
              'detail': {
                'code': 'video_too_long',
                'message': 'A real-time video can last at most 180 s.',
                'max_length_s': 180,
              }
            }));
      await n.loadPlan();
      n.setRealTime(true);
      await n.submit();
      expect(n.phase, VideoRequestPhase.error);
      expect(n.errorMessage, 'A real-time video can last at most 180 s.');
    });

    test('the preview is partial over 90 s', () async {
      final n = notifier(server(plan: planWith(lengths: {'4.0': 120.0})));
      await n.loadPlan();
      n.setLength(90);
      expect(n.previewIsPartial, isFalse);
      n.setRealTime(true);
      n.setSecondsPerDay(4.0);
      expect(n.previewIsPartial, isTrue);
    });

    test('the preview goes out of date on real-time, seconds per day and '
        'scope', () async {
      final n = notifier(server(plan: planWith(lengths: {'2.0': 16.0})),
          selection: selection);
      await n.loadPlan();
      await n.preview();
      expect(n.previewOutOfDate, isFalse);

      n.setRealTime(true);
      expect(n.previewOutOfDate, isTrue);
      n.setRealTime(false);
      expect(n.previewOutOfDate, isFalse);
      // The pace only matters in real-time.
      n.setSecondsPerDay(2.0);
      expect(n.previewOutOfDate, isFalse);

      n.setRealTime(true);
      await n.preview();
      expect(n.previewOutOfDate, isFalse);
      n.setSecondsPerDay(1.0);
      expect(n.previewOutOfDate, isTrue);
      n.setSecondsPerDay(2.0);
      expect(n.previewOutOfDate, isFalse);

      n.setSelectionOnly(true);
      expect(n.previewOutOfDate, isTrue);
      n.setSelectionOnly(false);
      expect(n.previewOutOfDate, isFalse);
    });

    test('switching to the full trip after consenting to a selection asks, '
        'at Create, only for the new ids', () async {
      final m = notifier(server(encrypted: true), selection: selection);
      await m.loadPlan();
      expect(m.phase, VideoRequestPhase.ready, reason: 'no consent at open');
      m.setSelectionOnly(true);
      await m.preview();
      expect(m.phase, VideoRequestPhase.consentNeeded);
      expect(m.consentIds, [7]);
      await m.acceptConsent();
      expect(m.phase, VideoRequestPhase.ready);
      expect(
          (body(sent.lastWhere(isPreviewCreate))['decrypted_geometry'] as Map)
              .keys,
          ['7']);

      final before = sent.length;
      m.setSelectionOnly(false);
      expect(sent, hasLength(before), reason: 'no plan, no consent asked');
      expect(m.phase, VideoRequestPhase.ready);
      await m.submit();
      expect(m.phase, VideoRequestPhase.consentNeeded);
      expect(m.consentIds, [8], reason: '7 is already decrypted');
      await m.acceptConsent();
      expect(m.phase, VideoRequestPhase.started);
      expect(
          (body(sent.lastWhere(isCreate))['decrypted_geometry'] as Map).keys,
          unorderedEquals(['7', '8']));
    });

    test("Preview's 409 asks, and the plan is fetched again with the "
        "consented geometry and the selection's days (D6)", () async {
      final n = notifier(server(encrypted: true),
          selection: (days: {'2026-07-03', '2026-07-01'}, activityIds: {7, 8}));
      await n.loadPlan();
      n.setSelectionOnly(true);
      await n.preview();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      expect(sent.where(isPlan), hasLength(1));
      await n.acceptConsent();
      final plans = sent.where(isPlan).toList();
      expect(plans, hasLength(2));
      final refetch = body(plans.last);
      // The selection's scope asked for 7 alone, as this server's rule does.
      expect((refetch['decrypted_geometry'] as Map).keys, ['7']);
      expect(refetch['selection_days'], ['2026-07-01', '2026-07-03']);
      expect(refetch.containsKey('days'), isFalse);
      expect(sent.indexOf(plans.last),
          lessThan(sent.indexOf(sent.lastWhere(isPreviewCreate))));
      expect(n.previewPhase, VideoPreviewPhase.done);
    });

    test('a selection request carries no geometry for activities outside '
        'the selected days (review R1-1)', () async {
      final n = notifier(server(encrypted: true), selection: selection);
      await n.loadPlan();
      await n.preview();
      await n.acceptConsent();
      expect(n.consentedCount, 2);

      n.setSelectionOnly(true);
      expect(n.phase, VideoRequestPhase.ready);
      expect(n.consentedCount, 1);
      await n.preview();
      await n.submit();
      for (final r in [
        sent.lastWhere(isPreviewCreate),
        sent.firstWhere(isCreate),
      ]) {
        expect((body(r)['decrypted_geometry'] as Map).keys, ['7'],
            reason: '${r.url}');
      }
    });

    test("declining Create's consent for the full trip keeps the scope, the "
        "selection's geometry and its preview (D7, review U6R1-2)", () async {
      final n = notifier(server(encrypted: true), selection: selection);
      await n.loadPlan();
      n.setSelectionOnly(true);
      await n.preview();
      await n.acceptConsent();
      expect(n.previewBytes, isNotNull);
      final plan = n.plan;

      n.setSelectionOnly(false);
      await n.submit();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      expect(n.consentIds, [8]);
      n.declineConsent();
      expect(n.phase, VideoRequestPhase.ready);
      expect(n.selectionOnly, isFalse, reason: 'the settings are intact');
      expect(n.plan, same(plan));
      expect(n.previewBytes, isNotNull);
      expect(n.previewOutOfDate, isTrue, reason: 'it was of the selection');
      expect(sent.where(isCreate), hasLength(1));

      // The selection's geometry is still there for the video.
      n.setSelectionOnly(true);
      expect(n.consentedCount, 1);
      await n.submit();
      final create = body(sent.lastWhere(isCreate));
      expect((create['decrypted_geometry'] as Map).keys, ['7']);
      expect(create['days'], ['2026-07-01']);
      expect(n.phase, VideoRequestPhase.started);
    });

    test("declining the full trip's consent, the selection then asks only "
        'for its days (review I1-1)', () async {
      final n = notifier(server(encrypted: true), selection: selection);
      await n.loadPlan();
      await n.submit();
      expect(n.consentIds, [7, 8]);
      n.declineConsent();
      expect(n.phase, VideoRequestPhase.ready);

      n.setSelectionOnly(true);
      await n.submit();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      expect(n.consentIds, [7]);
      expect(body(sent.last)['days'], ['2026-07-01']);
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.started);
      final create = body(sent.last);
      expect((create['decrypted_geometry'] as Map).keys, ['7']);
      expect(create['days'], ['2026-07-01']);
    });

    test("a full trip this device can't decrypt still lets the selection be "
        'made (review I1-1)', () async {
      final n = notifier(server(encrypted: true),
          selection: selection,
          fetchTrack: fakeFetch([], {
            8: {
              ...stored8(),
              'map': {'summary_polyline': 'v1.other.key'},
            },
          }));
      await n.loadPlan();
      await n.submit();
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.error);
      expect(sent.where((r) => body(r).containsKey('decrypted_geometry')),
          isEmpty);

      n.setSelectionOnly(true);
      await n.loadPlan();
      expect(n.selectionOnly, isTrue);
      await n.submit();
      expect(n.consentIds, [7]);
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.started);
      expect((body(sent.last)['decrypted_geometry'] as Map).keys, ['7']);
    });

    test('faded turned on after a selection-only consent: Create asks only '
        'for the remaining tracks', () async {
      // The overview group's server knows faded; here the scope rule is
      // enough: faded makes the create's scope the whole trip.
      final n = notifier((req) async {
        if (req.method == 'POST' &&
            !isPlan(req) &&
            body(req)['overview_context'] == 'faded') {
          final have =
              ((body(req)['decrypted_geometry'] as Map?) ?? const {}).keys;
          if (!have.contains('8')) {
            return _json(409, {
              'detail': {
                ...(consent409['detail'] as Map),
                'consent_required': [
                  for (final id in [7, 8])
                    if (!have.contains('$id')) id,
                ],
              }
            });
          }
        }
        return server(
            encrypted: true,
            plan: {...planWith(), 'overview_options': true})(req);
      }, selection: selection);
      await n.loadPlan();
      n.setCamera('overview');
      n.setSelectionOnly(true);
      await n.preview();
      expect(n.consentIds, [7]);
      await n.acceptConsent();

      n.setOverviewFaded(true);
      await n.submit();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      expect(n.consentIds, [8]);
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.started);
      final create = body(sent.last);
      expect(create['overview_context'], 'faded');
      expect((create['decrypted_geometry'] as Map).keys,
          unorderedEquals(['7', '8']));
    });

    group('an older server, whose plan has no days or real_time_lengths '
        '(review U6R1-4)', () {
      test('offers no 10 s, selection only or real-time, and no request '
          'carries pacing, seconds_per_day or days', () async {
        final n = notifier(server(plan: planJson(olderServer: true)),
            selection: selection);
        await n.loadPlan();
        expect(n.plan!.lengths, [30, 60, 90]);
        expect(n.canSelectOnly, isFalse);
        expect(n.canRealTime, isFalse);

        n.setLength(10);
        expect(n.lengthS, 60);
        n.setRealTime(true);
        expect(n.realTime, isFalse);
        n.setSelectionOnly(true);
        expect(n.selectionOnly, isFalse);
        expect(sent.where(isPlan), hasLength(1));

        await n.preview();
        await n.submit();
        expect(sent.where(isPreviewCreate), hasLength(1));
        expect(sent.where(isCreate), hasLength(1));
        for (final r in sent.where((r) => r.method == 'POST')) {
          for (final k in optionKeys) {
            expect(body(r).containsKey(k), isFalse, reason: '${r.url} $k');
          }
        }
      });

      test('10 s falls back to 30 s, and selection only and real-time turn '
          'off', () async {
        var p = planWith();
        final n =
            notifier((req) async => _json(200, p), selection: selection);
        await n.loadPlan();
        n.setLength(10);
        n.setRealTime(true);
        n.setSelectionOnly(true);
        expect((n.lengthS, n.realTime, n.selectionOnly), (10, true, true));

        p = planJson(olderServer: true);
        await n.loadPlan();
        expect(n.lengthS, 30);
        expect(n.realTime, isFalse);
        expect(n.selectionOnly, isFalse);
      });
    });

    group('a server without both_scopes (VIDEO_PLAN_ONCE_PLAN D8)', () {
      /// A server with the length options that plans one scope only.
      Map<String, dynamic> oneScope() =>
          {...planWith()..remove('both_scopes'), 'selection': null};

      test('offers no Selection only, and no request carries days', () async {
        final n = notifier(server(plan: oneScope()), selection: selection);
        await n.loadPlan();
        expect(n.plan!.bothScopes, isFalse);
        expect(n.plan!.lengthOptions, isTrue);
        expect(n.canSelectOnly, isFalse);
        n.setSelectionOnly(true);
        expect(n.selectionOnly, isFalse);
        expect(sent.where(isPlan), hasLength(1));
        // Real-time and 10 s still work: only the scope is off.
        expect(n.canRealTime, isTrue);

        await n.preview();
        await n.submit();
        expect(n.phase, VideoRequestPhase.started);
        for (final r in sent.where((r) => r.method == 'POST')) {
          expect(body(r).containsKey('days'), isFalse, reason: '${r.url}');
        }
      });

      test('a plan without it turns Selection only off', () async {
        var p = planWith();
        final n = notifier((req) async => _json(200, p), selection: selection);
        await n.loadPlan();
        n.setSelectionOnly(true);
        expect(n.selectionOnly, isTrue);

        p = oneScope();
        await n.loadPlan();
        expect(n.selectionOnly, isFalse);
        expect(n.canSelectOnly, isFalse);
      });
    });
  });

  group('overview framing and the faded trip (VIDEO_OVERVIEW_FRAMING_PLAN U4)',
      () {
    late List<http.Request> sent;
    late List<int> fetched;

    Map<String, dynamic> body(http.Request r) =>
        jsonDecode(r.body) as Map<String, dynamic>;

    bool isPlan(http.Request r) => r.url.path.endsWith('/video/plan');
    bool isCreate(http.Request r) => r.url.path == '/api/projects/Trip/video';
    bool isPreviewCreate(http.Request r) =>
        r.url.path == '/api/projects/Trip/video/preview';

    Set<String> geometryOf(http.Request r) =>
        ((body(r)['decrypted_geometry'] as Map?) ?? const {})
            .keys
            .cast<String>()
            .toSet();

    /// Activity 7 is on the selected day; 8 is outside it.
    const selection = (days: {'2026-07-01'}, activityIds: {7});
    const optionKeys = ['overview_framing', 'overview_context', 'trip_bounds'];

    /// A current server's plan, with the selection's figures; [older] leaves
    /// out `overview_options`.
    Map<String, dynamic> plan({bool older = false}) => {
          ...planJson(),
          'selection': {...planJson(), 'error': null},
          if (!older) 'overview_options': true,
        };

    /// Serves [plan]; previews done at once. When [encrypted], 7 and 8 are
    /// encrypted and a create or preview is checked as the server's
    /// `_consent` does: the scope is the whole trip without days or with the
    /// faded trip, else the selection (7); the whole-trip framing, not
    /// faded, needs `trip_bounds` for 8 (`bounds_required`). The plan never
    /// asks (VIDEO_PLAN_ONCE_PLAN D3).
    Future<http.Response> Function(http.Request) server(
            {bool encrypted = false, bool older = false}) =>
        (req) async {
          final path = req.url.path;
          if (req.method == 'POST' && encrypted && !isPlan(req)) {
            final b = body(req);
            final faded = b['overview_context'] == 'faded';
            final scope = b['days'] == null || faded ? ['7', '8'] : ['7'];
            final have = geometryOf(req);
            final missing = [
              for (final id in scope)
                if (!have.contains(id)) int.parse(id),
            ];
            final bounds = b['days'] != null &&
                    !faded &&
                    b['overview_framing'] == 'trip' &&
                    b['trip_bounds'] == null
                ? [8]
                : <int>[];
            if (missing.isNotEmpty || bounds.isNotEmpty) {
              return _json(409, {
                'detail': {
                  ...(consent409['detail'] as Map),
                  'consent_required': missing,
                  'bounds_required': bounds,
                  'quota': quotaOne,
                  'available': true,
                }
              });
            }
          }
          if (isPlan(req)) return _json(200, plan(older: older));
          if (path.endsWith('/video/preview')) return _json(201, {'job_id': 9});
          if (path.endsWith('/video/preview/9/bytes')) {
            return http.Response.bytes([1, 2, 3], 200,
                headers: {'content-type': 'image/webp'});
          }
          if (path.endsWith('/video/preview/9')) {
            return _json(200, {'status': 'done'});
          }
          return _json(201, {'job_id': 40});
        };

    /// Every phase the notifier goes through, to count consent prompts.
    late List<VideoRequestPhase> phases;
    int prompts() =>
        phases.where((p) => p == VideoRequestPhase.consentNeeded).length;

    VideoRequestNotifier notifier(
        Future<http.Response> Function(http.Request) handler) {
      sent = [];
      fetched = [];
      phases = [];
      final client = ApiClient(httpClient: MockClient((req) async {
        sent.add(req);
        return handler(req);
      }))
        ..setToken('jwt');
      late final VideoRequestNotifier n;
      n = VideoRequestNotifier(
        ref: const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner'),
        activities: activities,
        client: client,
        reveal: fakeReveal,
        fetchTrack: fakeFetch(fetched),
        selection: selection,
        wait: (_) async {},
      )..addListener(() {
          if (phases.isEmpty || phases.last != n.phase) phases.add(n.phase);
        });
      return n;
    }

    /// Overview on the selection, once the plan is loaded; nothing is asked
    /// (VIDEO_PLAN_ONCE_PLAN D3).
    Future<VideoRequestNotifier> onSelection(
        Future<http.Response> Function(http.Request) handler) async {
      final n = notifier(handler);
      await n.loadPlan();
      n.setCamera('overview');
      n.setSelectionOnly(true);
      expect(n.phase, VideoRequestPhase.ready);
      return n;
    }

    /// Overview on the selection, with the selection's track (7) consented
    /// through a preview.
    Future<VideoRequestNotifier> consentedSelection() async {
      final n = await onSelection(server(encrypted: true));
      await n.preview();
      expect(n.consentIds, [7]);
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.ready);
      expect(prompts(), 1);
      return n;
    }

    test('the options are sent only with Overview, Selection only and a '
        'server that takes them', () async {
      final n = await onSelection(server());
      expect(n.canOverviewOptions, isTrue);
      final before = sent.length;
      n.setOverviewFramingTrip(true);
      n.setOverviewFaded(true);
      expect(sent, hasLength(before), reason: 'local toggles (D2)');
      await n.preview();
      expect(body(sent.firstWhere(isPreviewCreate))['overview_framing'],
          'trip');
      expect(body(sent.firstWhere(isPreviewCreate))['overview_context'],
          'faded');

      // Another camera: kept, but neither offered nor sent.
      n.setCamera('variable');
      expect(n.canOverviewOptions, isFalse);
      expect(n.overviewFramingTrip, isTrue);
      await n.submit();
      for (final k in optionKeys) {
        expect(body(sent.firstWhere(isCreate)).containsKey(k), isFalse,
            reason: k);
      }

      // The full trip: not sent either.
      final m = await onSelection(server());
      m.setOverviewFaded(true);
      m.setSelectionOnly(false);
      expect(m.canOverviewOptions, isFalse);
      expect(m.overviewFaded, isTrue);
      await m.submit();
      for (final k in optionKeys) {
        expect(body(sent.firstWhere(isCreate)).containsKey(k), isFalse,
            reason: k);
      }
    });

    test('by default nothing new is sent', () async {
      final n = await onSelection(server());
      await n.preview();
      await n.submit();
      for (final r in sent.where((r) => r.method == 'POST')) {
        for (final k in optionKeys) {
          expect(body(r).containsKey(k), isFalse, reason: '${r.url} $k');
        }
      }
    });

    test('an older server: the options are neither offered nor sent',
        () async {
      final n = await onSelection(server(older: true));
      expect(n.canOverviewOptions, isFalse);
      final plans = sent.where(isPlan).length;
      n.setOverviewFramingTrip(true);
      n.setOverviewFaded(true);
      expect(sent.where(isPlan), hasLength(plans), reason: 'no new plan');
      await n.preview();
      await n.submit();
      for (final r in sent.where((r) => r.method == 'POST')) {
        for (final k in optionKeys) {
          expect(body(r).containsKey(k), isFalse, reason: '${r.url} $k');
        }
      }
    });

    test("faded sends the whole trip's tracks, otherwise only the "
        "selection's", () async {
      final n = notifier(server(encrypted: true));
      await n.loadPlan();
      await n.preview();
      await n.acceptConsent();
      expect(geometryOf(sent.lastWhere(isPreviewCreate)), {'7', '8'});
      n.setCamera('overview');
      n.setSelectionOnly(true);
      await n.preview();
      expect(geometryOf(sent.lastWhere(isPreviewCreate)), {'7'});

      final before = sent.length;
      n.setOverviewFaded(true);
      expect(sent, hasLength(before));
      expect(n.phase, VideoRequestPhase.ready);
      expect(n.consentedCount, 2);
      await n.preview();
      await n.submit();
      expect(geometryOf(sent.lastWhere(isPreviewCreate)), {'7', '8'});
      expect(geometryOf(sent.firstWhere(isCreate)), {'7', '8'});
      expect(prompts(), 1, reason: 'the full trip was consented already');
    });

    test('a 409 with bounds_required asks one consent, then sends the box '
        'and no track outside the selection', () async {
      final n = await onSelection(server(encrypted: true));
      expect(prompts(), 0, reason: 'nothing asked at open (D3)');
      final before = sent.length;
      n.setOverviewFramingTrip(true);
      expect(sent, hasLength(before));

      await n.preview();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      expect(n.consentIds, [7]);
      expect(n.boundsIds, [8]);
      expect(n.boundsToAsk, [8]);
      expect(n.consentDecryptCount, 2);
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.ready);
      expect(prompts(), 1);
      expect(fetched, [8], reason: '8 is decrypted, for the box');
      expect(n.sendsTripBounds, isTrue);
      expect(n.consentedCount, 1);
      expect(body(sent.lastWhere(isPlan)).containsKey('trip_bounds'), isFalse,
          reason: 'never sent to the plan (D2)');
      expect(geometryOf(sent.lastWhere(isPlan)), {'7'},
          reason: 'the box-only line never joins the tracks');

      final seen = phases.length;
      await n.submit();
      expect(phases.skip(seen), isNot(contains(VideoRequestPhase.consentNeeded)));
      for (final r in [
        sent.lastWhere(isPreviewCreate),
        sent.firstWhere(isCreate),
      ]) {
        expect(geometryOf(r), {'7'}, reason: '${r.url}');
        expect(body(r)['overview_framing'], 'trip');
        final box = body(r)['trip_bounds'] as Map;
        // Activity 8's decrypted endpoints, (48.85, 2.35) and (48.86, 2.36).
        expect(box['west'], closeTo(2.35, 1e-9));
        expect(box['south'], closeTo(48.85, 1e-9));
        expect(box['east'], closeTo(2.36, 1e-9));
        expect(box['north'], closeTo(48.86, 1e-9));
      }
    });

    test('with tracks already consented, the box asks no second consent',
        () async {
      final n = notifier(server(encrypted: true));
      await n.loadPlan();
      await n.preview();
      await n.acceptConsent();
      expect(fetched, [8]);
      n.setCamera('overview');
      n.setSelectionOnly(true);
      n.setOverviewFramingTrip(true);
      expect(prompts(), 1);

      // The 409 for the box is answered from the consented track: the
      // create goes ahead, so the dialog asks nothing.
      await n.submit();
      expect(n.phase, VideoRequestPhase.started);
      expect(prompts(), 2, reason: 'the 409 passed through consentNeeded');
      expect(fetched, [8], reason: 'nothing decrypted again');
      final create = body(sent.last);
      expect(sent.last.url.path, '/api/projects/Trip/video');
      expect(create['trip_bounds'], isNotNull);
      expect(geometryOf(sent.last), {'7'},
          reason: 'not faded: only the selection is sent as tracks');
    });

    test('after a box-only consent, faded or the full trip sends no track '
        'outside the selection and asks consent for the tracks (review R1-1)',
        () async {
      final n = await onSelection(server(encrypted: true));
      n.setOverviewFramingTrip(true);
      await n.preview();
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.ready);

      n.setOverviewFaded(true);
      await n.submit();
      expect(geometryOf(sent.last), {'7'},
          reason: "8's line was decrypted for the box only");
      expect(n.phase, VideoRequestPhase.consentNeeded);
      expect(n.consentIds, [8]);
      expect(n.boundsToAsk, isEmpty);
      n.declineConsent();
      expect(n.overviewFaded, isTrue, reason: 'the settings stay (D7)');
      expect(n.phase, VideoRequestPhase.ready);

      n.setSelectionOnly(false);
      await n.submit();
      expect(geometryOf(sent.last), {'7'});
      expect(n.phase, VideoRequestPhase.consentNeeded);
      expect(n.consentIds, [8]);
      n.declineConsent();
      expect(n.selectionOnly, isFalse);
      expect(n.phase, VideoRequestPhase.ready);

      for (final r in sent.where((r) => r.method == 'POST')) {
        expect(geometryOf(r).contains('8'), isFalse, reason: '${r.url}');
      }
    });

    test("declining Create's consent keeps the change, the plan and the "
        'preview, and sends no box (D7)', () async {
      final n = await consentedSelection();
      final before = n.plan;
      expect(n.previewOutOfDate, isFalse);

      n.setOverviewFramingTrip(true);
      expect(n.previewOutOfDate, isTrue);
      await n.submit();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      expect(n.boundsToAsk, [8]);
      n.declineConsent();
      expect(n.overviewFramingTrip, isTrue);
      expect(n.phase, VideoRequestPhase.ready);
      expect(n.plan, same(before));
      expect(n.previewBytes, isNotNull);
      expect(n.consentedCount, 1);
      expect(
          sent.where((r) =>
              r.method == 'POST' && body(r).containsKey('trip_bounds')),
          isEmpty);
      expect(fetched, isEmpty);
    });

    test('faded after a selection-only consent: Create asks only for the '
        'remaining tracks', () async {
      final n = await consentedSelection();
      n.setOverviewFaded(true);
      await n.submit();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      expect(n.consentIds, [8], reason: '7 is consented already');
      await n.acceptConsent();
      expect(n.phase, VideoRequestPhase.started);
      expect(geometryOf(sent.last), {'7', '8'});
      expect(body(sent.last)['overview_context'], 'faded');
    });

    test('no plan carries overview_framing, overview_context or trip_bounds, '
        "before or after a preview's consent (D2)", () async {
      final n = await onSelection(server(encrypted: true));
      n.setOverviewFramingTrip(true);
      n.setOverviewFaded(true);
      await n.loadPlan();
      await n.preview();
      expect(n.phase, VideoRequestPhase.consentNeeded);
      await n.acceptConsent();
      // Not faded: the box goes with the preview, made from the consented
      // track without asking, and still not with the plan.
      n.setOverviewFaded(false);
      await n.preview();
      expect(n.phase, VideoRequestPhase.ready);
      expect(n.sendsTripBounds, isTrue);
      await n.loadPlan();

      final plans = sent.where(isPlan).toList();
      expect(plans.length, greaterThanOrEqualTo(4));
      expect(plans.where((r) => body(r).containsKey('decrypted_geometry')),
          isNotEmpty);
      for (final r in plans) {
        for (final k in optionKeys) {
          expect(body(r).containsKey(k), isFalse, reason: k);
        }
        expect(body(r).containsKey('days'), isFalse);
        expect(body(r)['selection_days'], ['2026-07-01']);
      }
      expect(body(sent.lastWhere(isPreviewCreate))['trip_bounds'], isNotNull);
    });

    test('the preview goes out of date on each option', () async {
      final n = await onSelection(server());
      await n.preview();
      expect(n.previewOutOfDate, isFalse);

      n.setOverviewFramingTrip(true);
      expect(n.previewOutOfDate, isTrue);
      n.setOverviewFramingTrip(false);
      expect(n.previewOutOfDate, isFalse);

      n.setOverviewFaded(true);
      expect(n.previewOutOfDate, isTrue);
      await n.preview();
      expect(n.previewOutOfDate, isFalse);
      n.setOverviewFaded(false);
      expect(n.previewOutOfDate, isTrue);
    });
  });

  group('format (MOBILE_VIDEO_FORMAT_PLAN U4)', () {
    late List<http.Request> sent;

    Map<String, dynamic> body(http.Request r) =>
        jsonDecode(r.body) as Map<String, dynamic>;

    bool isPlan(http.Request r) => r.url.path.endsWith('/video/plan');
    bool isCreate(http.Request r) => r.url.path == '/api/projects/Trip/video';
    bool isPreviewCreate(http.Request r) =>
        r.url.path == '/api/projects/Trip/video/preview';

    /// A current server's plan listing both formats; [older] leaves out
    /// `formats`. Previews are done at once; the video is 40.
    Future<http.Response> Function(http.Request) server(
            {bool older = false, bool? removable}) =>
        (req) async {
          final path = req.url.path;
          if (isPlan(req)) {
            return _json(200, {
              ...planJson(),
              'resolutions': [720, 1080],
              if (!older) 'formats': ['wide', 'mobile'],
              'brand_mark_removable': ?removable,
            });
          }
          if (path.endsWith('/video/preview')) return _json(201, {'job_id': 9});
          if (path.endsWith('/video/preview/9/bytes')) {
            return http.Response.bytes([1, 2, 3], 200,
                headers: {'content-type': 'image/webp'});
          }
          if (path.endsWith('/video/preview/9')) {
            return _json(200, {'status': 'done'});
          }
          return _json(201, {'job_id': 40});
        };

    VideoRequestNotifier notifier(
        Future<http.Response> Function(http.Request) handler) {
      sent = [];
      final client = ApiClient(httpClient: MockClient((req) async {
        sent.add(req);
        return handler(req);
      }))
        ..setToken('jwt');
      return VideoRequestNotifier(
        ref: const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner'),
        activities: activities,
        client: client,
        reveal: fakeReveal,
        fetchTrack: fakeFetch([]),
        wait: (_) async {},
      );
    }

    test('the plan lists both formats; an older one only Wide', () {
      expect(VideoPlan.fromJson({'formats': ['wide', 'mobile']}).mobileFormat,
          isTrue);
      final older = VideoPlan.fromJson(const {});
      expect(older.formats, ['wide']);
      expect(older.mobileFormat, isFalse);
    });

    test('Wide by default: sent with the preview, the video and the next '
        'plan', () async {
      final n = notifier(server());
      await n.loadPlan();
      expect(n.canChooseFormat, isTrue);
      expect(n.format, 'wide');

      await n.preview();
      expect(body(sent.lastWhere(isPreviewCreate))['format'], 'wide');
      expect(n.previewSettings!.format, 'wide');
      await n.loadPlan();
      expect(body(sent.lastWhere(isPlan))['format'], 'wide');
      await n.submit();
      expect(body(sent.singleWhere(isCreate))['format'], 'wide');
      expect(body(sent.singleWhere(isCreate))['height'], 1080,
          reason: 'the height stays the tier');
    });

    test('choosing Mobile sends mobile', () async {
      final n = notifier(server());
      await n.loadPlan();
      n.setFormat('mobile');
      expect(n.format, 'mobile');

      await n.preview();
      expect(body(sent.lastWhere(isPreviewCreate))['format'], 'mobile');
      expect(n.previewSettings!.format, 'mobile');
      await n.submit();
      final create = body(sent.singleWhere(isCreate));
      expect(create['format'], 'mobile');
      expect(create['height'], 1080);
    });

    test('an unknown format is ignored', () async {
      final n = notifier(server());
      await n.loadPlan();
      n.setFormat('square');
      expect(n.format, 'wide');
    });

    test('changing the format makes the preview out of date', () async {
      final n = notifier(server());
      await n.loadPlan();
      await n.preview();
      expect(n.previewOutOfDate, isFalse);

      n.setFormat('mobile');
      expect(n.previewOutOfDate, isTrue);
      expect(n.previewSettings!.format, 'wide',
          reason: 'the shown preview keeps its own format');
      n.setFormat('wide');
      expect(n.previewOutOfDate, isFalse);

      n.setFormat('mobile');
      await n.preview();
      expect(n.previewOutOfDate, isFalse);
    });

    test('a plan without formats offers none and sends none', () async {
      final n = notifier(server(older: true));
      await n.loadPlan();
      expect(n.canChooseFormat, isFalse);
      n.setFormat('mobile');
      expect(n.format, 'wide');

      await n.preview();
      expect(n.previewSettings!.format, 'wide');
      await n.loadPlan();
      await n.submit();
      expect(sent.where((r) => r.method == 'POST'), hasLength(4));
      for (final r in sent.where((r) => r.method == 'POST')) {
        expect(body(r).containsKey('format'), isFalse, reason: '${r.url}');
      }
    });

    test('the plan says whether the mark can be turned off; absent means no',
        () {
      expect(VideoPlan.fromJson({'brand_mark_removable': true}).brandMarkRemovable,
          isTrue);
      expect(
          VideoPlan.fromJson({'brand_mark_removable': false}).brandMarkRemovable,
          isFalse);
      expect(VideoPlan.fromJson(const {}).brandMarkRemovable, isFalse);
    });

    test('turning the mark off sends brand_mark false, and only then',
        () async {
      final n = notifier(server(removable: true));
      await n.loadPlan();
      expect(n.canChooseBrandMark, isTrue);
      expect(n.brandMark, isTrue);

      await n.preview();
      await n.submit();
      expect(body(sent.lastWhere(isPreviewCreate)).containsKey('brand_mark'),
          isFalse);
      expect(body(sent.singleWhere(isCreate)).containsKey('brand_mark'),
          isFalse);

      final off = notifier(server(removable: true));
      await off.loadPlan();
      off.setBrandMark(false);
      await off.preview();
      expect(body(sent.lastWhere(isPreviewCreate))['brand_mark'], isFalse);
      await off.submit();
      expect(body(sent.singleWhere(isCreate))['brand_mark'], isFalse);
      expect(body(sent.singleWhere(isPlan)).containsKey('brand_mark'), isFalse);
    });

    test('changing the mark makes a shown preview out of date', () async {
      final n = notifier(server(removable: true));
      await n.loadPlan();
      await n.preview();
      expect(n.previewOutOfDate, isFalse);

      n.setBrandMark(false);
      expect(n.previewOutOfDate, isTrue);
      await n.preview();
      expect(n.previewOutOfDate, isFalse);
      n.setBrandMark(true);
      expect(n.previewOutOfDate, isTrue);
    });

    test('a plan that does not allow it offers no choice and sends none',
        () async {
      for (final removable in [false, null]) {
        final n = notifier(server(removable: removable));
        await n.loadPlan();
        expect(n.canChooseBrandMark, isFalse);
        n.setBrandMark(false);
        expect(n.brandMark, isTrue);

        await n.preview();
        await n.submit();
        for (final r in sent.where((r) => r.method == 'POST')) {
          expect(body(r).containsKey('brand_mark'), isFalse,
              reason: '${r.url}');
        }
      }
    });
  });
}
