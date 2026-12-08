// Tests VideoStatusNotifier's poll loop and in-app download against a fake
// HTTP client, the same approach as poster_status_card_test.dart: a zero
// poll interval plus pumpEventQueue() instead of real waits.

import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/core/store_review.dart';
import 'package:traxjourney_client/src/projects/video_status_card.dart';

http.Response _json(int status, Object body) => http.Response(
      jsonEncode(body),
      status,
      headers: {'content-type': 'application/json'},
    );

/// Counts the review prompts the cards ask for (issue #714).
class _CountingReview implements StoreReview {
  int calls = 0;

  @override
  Future<void> maybeAsk() async => calls++;
}

void main() {
  final review = _CountingReview();
  final realReview = storeReview;
  setUp(() => storeReview = review..calls = 0);
  tearDown(() => storeReview = realReview);

  setUp(() => SharedPreferences.setMockInitialValues({}));

  test('polls to done, then downloads the MP4 through the job route', () async {
    var polls = 0;
    final paths = <String>[];
    final client = ApiClient(httpClient: MockClient((req) async {
      paths.add(req.url.path);
      if (req.url.path.endsWith('/download')) {
        return http.Response.bytes([1, 2, 3], 200,
            headers: {'content-type': 'video/mp4'});
      }
      polls++;
      return _json(200, {
        'status': polls < 3 ? 'running' : 'done',
        'stage': 'Rendering',
        'progress': polls < 3 ? 0.5 : 1.0,
        'error_message': null,
        'expires_at': null,
      });
    }))
      ..setToken('jwt');
    Uint8List? saved;
    String? name;
    final n = VideoStatusNotifier(
      client: client,
      pollInterval: Duration.zero,
      save: (b, f) {
        saved = b;
        name = f;
      },
    );

    await n.start(ref: const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner'), jobId: 4);
    expect(n.state, VideoCardState.rendering);
    await pumpEventQueue(times: 20);
    expect(n.state, VideoCardState.done);
    expect(polls, 3);
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.getString('video_job_pending'), isNull);

    await n.download();
    expect(paths.last, '/api/projects/Trip/video/4/download');
    expect(saved, [1, 2, 3]);
    expect(name, 'Trip.mp4');
    expect(n.downloadError, isNull);
    n.dispose();
  });

  test('a failed job is shown as failed; expired as expired', () async {
    for (final (status, want) in [
      ('failed', VideoCardState.failed),
      ('expired', VideoCardState.expired),
    ]) {
      final client = ApiClient(httpClient: MockClient((_) async =>
          _json(200, {'status': status, 'progress': 0.0})));
      final n = VideoStatusNotifier(client: client, pollInterval: Duration.zero);
      await n.start(ref: const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner'), jobId: 1);
      await pumpEventQueue(times: 10);
      expect(n.state, want);
      n.dispose();
    }
  });

  test('resume picks a running job back up', () async {
    SharedPreferences.setMockInitialValues({
      'video_job_pending': jsonEncode({'id': 'Trip', 'name': 'Trip', 'jobId': 9}),
    });
    final client = ApiClient(httpClient: MockClient((_) async =>
        _json(200, {'status': 'running', 'progress': 0.25})));
    final n = VideoStatusNotifier(
        client: client, pollInterval: const Duration(hours: 1));
    await n.resume(const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner'));
    expect(n.state, VideoCardState.rendering);
    expect(n.progress, 0.25);
    n.dispose();
  });

  group('store review (issue #714)', () {
    Future<VideoStatusNotifier> tracked(String status,
        {int downloadStatus = 200}) async {
      final client = ApiClient(httpClient: MockClient((req) async {
        if (req.url.path.endsWith('/download')) {
          return http.Response.bytes([1], downloadStatus);
        }
        return _json(200, {'status': status, 'progress': 1.0});
      }))
        ..setToken('jwt');
      final n = VideoStatusNotifier(
          client: client, pollInterval: Duration.zero, save: (_, _) {});
      await n.start(
          ref: const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner'),
          jobId: 1);
      await pumpEventQueue(times: 20);
      return n;
    }

    test('a successful download asks once', () async {
      final n = await tracked('done');
      expect(review.calls, 0);
      await n.download();
      expect(review.calls, 1);
      n.dispose();
    });

    test('a failed download does not ask', () async {
      final n = await tracked('done', downloadStatus: 500);
      await n.download();
      expect(n.downloadError, isNotNull);
      expect(review.calls, 0);
      n.dispose();
    });

    test('done then dismissed asks', () async {
      final n = await tracked('done');
      expect(n.state, VideoCardState.done);
      await n.dismiss();
      expect(review.calls, 1);
      n.dispose();
    });

    test('failed or expired then dismissed does not ask', () async {
      for (final status in ['failed', 'expired']) {
        final n = await tracked(status);
        await n.dismiss();
        n.dispose();
      }
      expect(review.calls, 0);
    });
  });

  group('the stored job (issue #681)', () {
    test('an id-less stored job is dropped, not resumed', () async {
      SharedPreferences.setMockInitialValues({
        'video_job_pending': jsonEncode({'name': 'Trip', 'role': 'owner', 'jobId': 9}),
      });
      var calls = 0;
      final client = ApiClient(httpClient: MockClient((_) async {
        calls++;
        return _json(200, {'status': 'running', 'progress': 0.25});
      }));
      final n = VideoStatusNotifier(
          client: client, pollInterval: const Duration(hours: 1));

      await n.resume(const ProjectRef(id: 't1', name: 'Trip', role: 'owner'));

      expect(n.state, VideoCardState.hidden);
      expect(calls, 0);
      final prefs = await SharedPreferences.getInstance();
      expect(prefs.containsKey('video_job_pending'), isFalse);
      n.dispose();
    });

    test('a stored id resumes, whatever name the trip has now', () async {
      SharedPreferences.setMockInitialValues({
        'video_job_pending': jsonEncode(
            {'id': 't1', 'name': 'Trip', 'role': 'owner', 'jobId': 9}),
      });
      final paths = <String>[];
      final client = ApiClient(httpClient: MockClient((req) async {
        paths.add(req.url.path);
        return _json(200, {'status': 'running', 'progress': 0.25});
      }));
      final n = VideoStatusNotifier(
          client: client, pollInterval: const Duration(hours: 1));

      // Renamed since, and opened from a URL that carries the id only.
      await n.resume(const ProjectRef.fromUrl('t1'));

      expect(n.state, VideoCardState.rendering);
      expect(paths, ['/api/projects/t1/video/9']);
      n.dispose();
    });

    test('a resumed job downloads under the trip name, not ".mp4"', () async {
      SharedPreferences.setMockInitialValues({
        'video_job_pending': jsonEncode(
            {'id': 't1', 'name': 'Trip', 'role': 'owner', 'jobId': 9}),
      });
      var statusCalls = 0;
      final client = ApiClient(httpClient: MockClient((req) async {
        if (req.url.path.endsWith('/download')) {
          return http.Response.bytes([1], 200,
              headers: {'content-type': 'video/mp4'});
        }
        // Running when resumed, done by the first poll.
        statusCalls++;
        return _json(200, {
          'status': statusCalls == 1 ? 'running' : 'done',
          'progress': statusCalls == 1 ? 0.25 : 1.0,
        });
      }))
        ..setToken('jwt');
      String? name;
      final n = VideoStatusNotifier(
          client: client,
          pollInterval: Duration.zero,
          save: (b, f) => name = f);

      // Opened from a URL that carries the id only: the name is empty.
      await n.resume(const ProjectRef.fromUrl('t1'));
      await pumpEventQueue(times: 20);
      expect(n.state, VideoCardState.done);
      await n.download();

      expect(name, 'Trip.mp4');
      n.dispose();
    });

    test("another trip's stored job is left alone", () async {
      final stored = jsonEncode(
          {'id': 't2', 'name': 'Trip', 'role': 'owner', 'jobId': 9});
      SharedPreferences.setMockInitialValues({'video_job_pending': stored});
      var calls = 0;
      final client = ApiClient(httpClient: MockClient((_) async {
        calls++;
        return _json(200, {'status': 'running', 'progress': 0.25});
      }));
      final n = VideoStatusNotifier(
          client: client, pollInterval: const Duration(hours: 1));

      // Same name, another trip.
      await n.resume(const ProjectRef(id: 't1', name: 'Trip', role: 'owner'));

      expect(n.state, VideoCardState.hidden);
      expect(calls, 0);
      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString('video_job_pending'), stored);
      n.dispose();
    });

    test('a started job is stored with its trip id', () async {
      final client = ApiClient(httpClient: MockClient((_) async =>
          _json(200, {'status': 'running', 'progress': 0.5})));
      final n = VideoStatusNotifier(
          client: client, pollInterval: const Duration(hours: 1));

      await n.start(
          ref: const ProjectRef(id: 't1', name: 'Trip', role: 'owner'), jobId: 4);

      final prefs = await SharedPreferences.getInstance();
      final saved = jsonDecode(prefs.getString('video_job_pending')!)
          as Map<String, dynamic>;
      expect(saved['id'], 't1');
      expect(saved['jobId'], 4);
      n.dispose();
    });
  });
}
