/// Uploads under projects/ go through ApiClient.send — issue #703.
///
/// When another device ends the session, an upload gets a 401 carrying
/// `WWW-Authenticate: Bearer error="invalid_token"`. Each upload must sign the
/// device out like any other request, and keep its own handling of a refusal.
library;

import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/projects/projects_notifier.dart';
import 'package:traxjourney_client/src/projects/projects_service.dart';
import 'package:traxjourney_client/src/projects/sync_import_notifier.dart';
import 'package:traxjourney_client/src/projects/upload/trip_file.dart';

import '../helpers/signed_in.dart';
import 'trip_file_fixture.dart';

const _base = 'https://api.test';
const _ref = ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');

const _challenge = {'www-authenticate': 'Bearer error="invalid_token"'};

http.Response _sessionEnded() =>
    http.Response('{"detail":"Session expired"}', 401, headers: _challenge);

class _FakeProjectsService extends ProjectsService {
  @override
  Future<List<Map<String, dynamic>>> list() async => [];
}

class _FakeUploader implements TripFileUploader {
  _FakeUploader(this.answer);
  final TripFileUploadResponse answer;

  @override
  Future<TripFileUploadResponse> send({
    required Uri url,
    required Map<String, String> headers,
    required String field,
    required String filename,
    required TripFile file,
  }) async =>
      answer;
}

void main() {
  late ApiClient savedApi;
  late List<http.BaseRequest> sent;
  late http.Response Function(http.BaseRequest) respond;
  late int fired;
  late String token;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    savedApi = api;
    sent = [];
    fired = 0;
    token = fakeJwt(sub: 7);
    api = ApiClient(
        baseUrl: _base,
        httpClient: MockClient((req) async {
          sent.add(req);
          return respond(req);
        }))
      ..setToken(token)
      ..onSessionEnded = () => fired++;
  });

  tearDown(() => api = savedApi);

  final bytes = Uint8List.fromList([1, 2, 3]);

  /// One upload per case: its answer decides what [fired] and the result must
  /// be. [refused] is what the site returns when the upload fails.
  void uploadCases(String name, Future<Object?> Function() run,
      {required Object? refused, String? okBody}) {
    group(name, () {
      test('sends the current token', () async {
        respond = (_) => http.Response(okBody ?? '{"uuid":"u1"}', 200);
        await run();
        expect(sent.first.headers['Authorization'], 'Bearer $token');
      });

      test('a session-ended 401 fires onSessionEnded, and fails as before',
          () async {
        respond = (_) => _sessionEnded();
        expect(await run(), refused);
        expect(fired, 1);
      });

      test('a plain 401 does not fire it', () async {
        respond = (_) => http.Response('{"detail":"no"}', 401);
        expect(await run(), refused);
        expect(fired, 0);
      });

      test('a 404 does not fire it', () async {
        respond = (_) => http.Response('{"detail":"no"}', 404);
        expect(await run(), refused);
        expect(fired, 0);
      });
    });
  }

  ProjectNotifier notifier() =>
      ProjectNotifier(ProjectService())..ref = _ref;

  uploadCases('uploadJournalPhoto',
      () => notifier().uploadJournalPhoto('j1', bytes, 'a.jpg'),
      refused: null);
  uploadCases('uploadMemoryPhoto',
      () => notifier().uploadMemoryPhoto('m1', bytes, 'a.jpg'),
      refused: null);
  uploadCases('replaceMemoryPhoto',
      () => notifier().replaceMemoryPhoto('m1', 'old', bytes, 'a.jpg'),
      refused: null);
  uploadCases('uploadPersonAvatar',
      () => notifier().uploadPersonAvatar(3, bytes, 'a.jpg'),
      refused: false, okBody: '{}');

  test('a signed-out upload sends nothing', () async {
    api = ApiClient(
        baseUrl: _base,
        httpClient: MockClient((req) async {
          sent.add(req);
          return http.Response('{}', 200);
        }));

    expect(await notifier().uploadMemoryPhoto('m1', bytes, 'a.jpg'), isNull);
    expect(sent, isEmpty);
  });

  group('importFile', () {
    test('a session-ended 401 fires onSessionEnded and still throws',
        () async {
      respond = (_) => _sessionEnded();
      final dir = Directory.systemTemp.createTempSync('importfile');
      addTearDown(() => dir.deleteSync(recursive: true));
      final tmp = File('${dir.path}/a.traxj')..writeAsBytesSync([1, 2, 3]);

      await expectLater(
          ProjectsService().importFile(tmp), throwsA(isA<ApiException>()));
      expect(fired, 1);
      expect(sent.single.headers['Authorization'], 'Bearer $token');
    });
  });

  group('the trip import (streaming uploader)', () {
    Future<ProjectsNotifier> run(TripFileUploadResponse answer) async {
      final n = ProjectsNotifier(_FakeProjectsService(),
          uploader: _FakeUploader(answer));
      await n.uploadProjectFile(
          file: MemoryTripFile([1]), name: 'Alps', extension: 'zip');
      return n;
    }

    test('a session-ended 401 fires onSessionEnded, and the error is kept',
        () async {
      final n = await run((
        statusCode: 401,
        body: '{"detail":"Session expired"}',
        headers: _challenge,
      ));

      expect(fired, 1);
      expect(n.error, isNotNull);
    });

    test('a plain 401 does not fire it', () async {
      await run((statusCode: 401, body: '{"detail":"no"}', headers: const {}));
      expect(fired, 0);
    });

    test('a 404 does not fire it', () async {
      await run((statusCode: 404, body: '{"detail":"no"}', headers: _challenge));
      expect(fired, 0);
    });

    test('a 201 does not fire it', () async {
      await run((
        statusCode: 201,
        body: jsonEncode({'trip_id': 'Alps', 'name': 'Alps'}),
        headers: const {},
      ));
      expect(fired, 0);
    });
  });

  group('the sync photo upload', () {
    /// A Polarsteps step with one photo; [photoHost] answers the external
    /// fetch, which carries no token.
    Future<void> run() async {
      final n = SyncImportNotifier(stravaActivities: const [], psSteps: [
        {
          'id': 1,
          'date': '2026-01-01',
          'name': 'Step',
          'photos': [
            {'url': 'https://photos.example/p.jpg'},
          ],
        },
      ]);
      await http.runWithClient(
        () => n.importSelected(const ProjectRef(
            id: 'Trip', name: 'Trip', role: 'editor', ownerId: 8)),
        () => MockClient((req) async => http.Response.bytes([9, 9], 200)),
      );
    }

    test('a session-ended 401 on the upload fires onSessionEnded', () async {
      respond = (req) => req.url.path == '/api/memories/'
          ? http.Response('{"id": 5}', 200)
          : _sessionEnded();
      await run();

      final upload = sent.last;
      expect(upload.url.path, '/api/memories/5/photos');
      expect(upload.headers['Authorization'], 'Bearer $token');
      expect(fired, 1);
    });

    test('a plain 401 or a 404 on the upload does not fire it', () async {
      for (final status in [401, 404]) {
        respond = (req) => req.url.path == '/api/memories/'
            ? http.Response('{"id": 5}', 200)
            : http.Response('{"detail":"no"}', status);
        await run();
      }
      expect(fired, 0);
    });
  });
}
