/// Re-sync and replace of an already-imported Polarsteps step's photos (#565,
/// U3): what the notifier sends, and what the import screen offers and asks.
library;

import 'dart:async';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:provider/provider.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/polarsteps_import_notifier.dart';
import 'package:traxjourney_client/src/projects/polarsteps_import_screen.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';

const _ref = ProjectRef(id: 'Trip', name: 'Trip', ownerId: 1, role: 'owner');

/// Every request sent, in order.
final List<http.Request> _sent = [];

/// Status the prepare call answers with, and its body.
int _prepareStatus = 200;
Object _prepareBody = {'ok': true};

/// When set, the prepare call waits for it — a re-sync still in flight.
Future<void>? _prepareHold;

http.Response _json(int status, Object body) => http.Response(
    jsonEncode(body), status,
    headers: {'content-type': 'application/json'});

ApiClient _client() => ApiClient(
    httpClient: MockClient((req) async {
      _sent.add(req);
      if (req.url.path.endsWith('/photos/resync')) {
        await _prepareHold;
        return _json(_prepareStatus, _prepareBody);
      }
      if (req.url.path.endsWith('/photos/from-url')) return _json(202, {});
      if (req.url.path == '/api/polarsteps/trips') return _json(200, []);
      return _json(404, {'detail': 'unexpected ${req.url.path}'});
    }))
  ..setToken(_jwt(sub: 1));

String _jwt({required int sub}) {
  String part(Map<String, Object> m) =>
      base64Url.encode(utf8.encode(jsonEncode(m))).replaceAll('=', '');
  return '${part({'alg': 'none'})}.${part({'sub': '$sub'})}.sig';
}

Map<String, dynamic> _step({
  int id = 7,
  Object? memoryId = 42,
  int photos = 3,
}) =>
    {
      'id': id,
      'name': 'Lisbon',
      'date': '2024-01-01',
      'already_imported': true,
      'memory_id': ?memoryId,
      'photos': [
        for (var i = 0; i < photos; i++)
          {'url': 'https://example.com/$i.jpg', 'thumb_url': ''},
      ],
    };

Map<String, dynamic> _body(http.Request r) =>
    jsonDecode(r.body) as Map<String, dynamic>;

List<http.Request> _posts(String suffix) =>
    _sent.where((r) => r.url.path.endsWith(suffix)).toList();

/// The requests that change something (the screen also lists trips on load).
List<http.Request> _writes() =>
    _sent.where((r) => r.method == 'POST').toList();

/// A project notifier that records the reload and the polling it is asked for.
class _RecordingProject extends ProjectNotifier {
  final List<ProjectRef> loaded = [];
  final List<ProjectRef> polled = [];

  _RecordingProject() : super(ProjectService());

  @override
  Future<void> load(ProjectRef ref) async => loaded.add(ref);

  @override
  void startPhotoPolling(ProjectRef ref,
      {Duration interval = const Duration(seconds: 3), int maxTicks = 60}) {
    polled.add(ref);
  }
}

void main() {
  setUp(() {
    _sent.clear();
    _prepareStatus = 200;
    _prepareBody = {'ok': true};
    _prepareHold = null;
  });

  group('notifier', () {
    test('merge prepares, then posts each photo with its index and rerank',
        () async {
      final n = PolarstepsImportNotifier(client: _client());

      final out = await n.resyncStepPhotos(_step(), replace: false);

      expect(out.success, isTrue);
      expect(out.queued, 3);
      final prepare = _posts('/photos/resync').single;
      expect(prepare.url.path, '/api/memories/42/photos/resync');
      expect(_body(prepare), {'mode': 'merge'});
      final posts = _posts('/photos/from-url');
      expect(posts, hasLength(3));
      expect(_sent.first.url.path, endsWith('/photos/resync'));
      expect(posts.map((r) => _body(r)['order']).toSet(), {0, 1, 2});
      for (final r in posts) {
        expect(_body(r)['rerank'], isTrue);
        expect(r.url.path, '/api/memories/42/photos/from-url');
      }
    });

    test('replace sends photo_count and posts without rerank', () async {
      final n = PolarstepsImportNotifier(client: _client());

      final out = await n.resyncStepPhotos(_step(), replace: true);

      expect(out.success, isTrue);
      expect(_body(_posts('/photos/resync').single),
          {'mode': 'replace', 'photo_count': 3});
      final posts = _posts('/photos/from-url');
      expect(posts, hasLength(3));
      for (final r in posts) {
        expect(_body(r).containsKey('rerank'), isFalse);
      }
    });

    test('photos without a link are not queued nor counted', () async {
      final n = PolarstepsImportNotifier(client: _client());
      final step = _step(photos: 2);
      (step['photos'] as List).insert(1, {'url': '', 'thumb_url': ''});

      await n.resyncStepPhotos(step, replace: true);

      expect(_body(_posts('/photos/resync').single)['photo_count'], 2);
      // The index stays the photo's position in the step.
      expect(_posts('/photos/from-url').map((r) => _body(r)['order']).toSet(),
          {0, 2});
    });

    test('a step without memory_id sends nothing and fails', () async {
      final n = PolarstepsImportNotifier(client: _client());

      final out = await n.resyncStepPhotos(_step(memoryId: null), replace: false);

      expect(out.success, isFalse);
      expect(out.prepared, isFalse);
      expect(_sent, isEmpty);
    });

    test('a failed prepare call queues no photo and carries the server wording',
        () async {
      _prepareStatus = 409;
      _prepareBody = {'detail': 'This step has no photos to download.'};
      final n = PolarstepsImportNotifier(client: _client());

      final out = await n.resyncStepPhotos(_step(), replace: true);

      expect(out.success, isFalse);
      expect(out.prepared, isFalse);
      expect(out.message, 'This step has no photos to download.');
      expect(_posts('/photos/from-url'), isEmpty);
    });

    test('a failing post is counted, the run still counts as prepared',
        () async {
      final client = ApiClient(
          httpClient: MockClient((req) async {
        if (req.url.path.endsWith('/photos/resync')) {
          return _json(200, {'ok': true});
        }
        return _body(req)['order'] == 1
            ? _json(500, {'detail': 'boom'})
            : _json(202, {});
      }));
      final n = PolarstepsImportNotifier(client: client);

      final out = await n.resyncStepPhotos(_step(), replace: false);

      expect(out.success, isFalse);
      expect(out.prepared, isTrue);
      expect(out.queued, 2);
      expect(out.failed, 1);
    });

    test('ownership is loaded with the trip and false when unknown', () async {
      final client = ApiClient(
          httpClient: MockClient((req) async => req.url.path.endsWith('/meta')
              ? _json(500, {'detail': 'down'})
              : _json(200, <Object>[])))
        ..setToken(_jwt(sub: 1));
      final n = PolarstepsImportNotifier(client: client)..projectRef = _ref;
      await n.selectTrip({'id': 1, 'name': 'T'});
      expect(n.ownsTrip, isTrue);

      final friend = PolarstepsImportNotifier(client: client)
        ..projectRef =
            const ProjectRef(id: 'Trip', name: 'Trip', ownerId: 2, role: 'editor');
      await friend.selectTrip({'id': 1, 'name': 'T'});
      expect(friend.ownsTrip, isFalse);

      final unknown = PolarstepsImportNotifier(client: client)
        ..projectRef = ProjectRef.fromUrl('Trip');
      await unknown.selectTrip({'id': 1, 'name': 'T'});
      expect(unknown.ownsTrip, isFalse);
    });
  });

  group('screen', () {
    late PolarstepsImportNotifier notifier;
    late _RecordingProject project;

    Future<void> pump(
      WidgetTester tester, {
      required List<Map<String, dynamic>> steps,
      bool owner = true,
    }) async {
      tester.view.physicalSize = const Size(600, 1200);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.reset);
      notifier = PolarstepsImportNotifier(client: _client())
        ..selectedTrip = {'id': 1, 'name': 'Trip'}
        ..steps = steps
        ..alreadyImportedIds.addAll([for (final s in steps) s['id'] as int])
        ..ownsTrip = owner;
      project = _RecordingProject();
      await tester.pumpWidget(MaterialApp(
        home: MultiProvider(
          providers: [
            // Created with the screen and disposed with it, as the route
            // does; the project notifier is app-wide.
            ChangeNotifierProvider<PolarstepsImportNotifier>(
                create: (_) => notifier),
            ChangeNotifierProvider<ProjectNotifier>.value(value: project),
          ],
          child: const PolarstepsImportScreen(tripId: 'Trip'),
        ),
      ));
      await tester.pump();
      await tester.pump();
    }

    Future<void> openMenu(WidgetTester tester) async {
      await tester.tap(find.byTooltip('Photo actions'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));
    }

    testWidgets('the owner sees both actions', (tester) async {
      await pump(tester, steps: [_step()]);
      await openMenu(tester);

      expect(find.text('Re-sync photos'), findsOneWidget);
      expect(find.text('Replace all photos…'), findsOneWidget);
    });

    testWidgets('an editor sees Re-sync photos only', (tester) async {
      await pump(tester, steps: [_step()], owner: false);
      await openMenu(tester);

      expect(find.text('Re-sync photos'), findsOneWidget);
      expect(find.text('Replace all photos…'), findsNothing);
    });

    testWidgets('Replace all photos… is disabled for a step without photos',
        (tester) async {
      await pump(tester, steps: [_step(photos: 0)]);
      await openMenu(tester);

      final item = tester.widget<PopupMenuItem<Object?>>(
          find.ancestor(
              of: find.text('Replace all photos…'),
              matching: find.byWidgetPredicate((w) => w is PopupMenuItem)));
      expect(item.enabled, isFalse);
    });

    testWidgets('a step without memory_id has no menu', (tester) async {
      await pump(tester, steps: [_step(memoryId: null)]);

      expect(find.byTooltip('Photo actions'), findsNothing);
      expect(find.text('Already imported'), findsOneWidget);
    });

    testWidgets('Re-sync photos sends at once, reloads and polls',
        (tester) async {
      await pump(tester, steps: [_step()]);
      await openMenu(tester);
      await tester.tap(find.text('Re-sync photos'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));

      expect(_posts('/photos/resync'), hasLength(1));
      expect(_posts('/photos/from-url'), hasLength(3));
      expect(project.loaded, hasLength(1));
      expect(project.polled, hasLength(1));
      expect(find.text('3 photos queued'), findsOneWidget);
    });

    testWidgets('Replace sends nothing until the confirmation is accepted',
        (tester) async {
      await pump(tester, steps: [_step()]);
      await openMenu(tester);
      await tester.tap(find.text('Replace all photos…'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));

      expect(find.text('Replace photos'), findsOneWidget);
      expect(find.textContaining('"Lisbon"'), findsOneWidget);
      expect(find.textContaining('added by hand'), findsOneWidget);
      expect(find.textContaining('3 photos are downloaded again'),
          findsOneWidget);
      expect(_writes(), isEmpty);

      await tester.tap(find.text('Cancel'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));
      expect(_writes(), isEmpty);
      expect(project.loaded, isEmpty);

      await openMenu(tester);
      await tester.tap(find.text('Replace all photos…'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));
      await tester.tap(find.text('Replace photos'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));

      expect(_body(_posts('/photos/resync').single),
          {'mode': 'replace', 'photo_count': 3});
      expect(project.loaded, hasLength(1));
      expect(project.polled, hasLength(1));
    });

    /// Starts a re-sync, leaves the screen while its prepare call is out, sets
    /// the trip the app has open to [openTrip], then lets the run finish.
    Future<void> leaveMidRun(WidgetTester tester,
        {required ProjectRef? openTrip}) async {
      final hold = Completer<void>();
      _prepareHold = hold.future;
      await pump(tester, steps: [_step()]);
      await openMenu(tester);
      await tester.tap(find.text('Re-sync photos'));
      await tester.pump();
      expect(_posts('/photos/resync'), hasLength(1));

      // Back: the screen and its import notifier go, the project notifier
      // stays.
      await tester.pumpWidget(const SizedBox());
      expect(() => ChangeNotifier.debugAssertNotDisposed(notifier),
          throwsFlutterError);
      project.ref = openTrip;
      hold.complete();
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));

      expect(_posts('/photos/from-url'), hasLength(3));
    }

    testWidgets('leaving the screen mid-run still reloads and polls the trip',
        (tester) async {
      // A replace deletes the memory's photos first: without the reload the
      // trip view keeps showing them, as 404 thumbnails.
      await leaveMidRun(tester, openTrip: _ref);

      expect(project.loaded, [_ref]);
      expect(project.polled, hasLength(1));
    });

    testWidgets('leaving mid-run for another trip, or none, reloads nothing',
        (tester) async {
      // The project notifier is app-wide: a load would put this trip in the
      // screen of the trip opened since.
      const other =
          ProjectRef(id: 'Other', name: 'Other', ownerId: 1, role: 'owner');
      await leaveMidRun(tester, openTrip: other);
      expect(project.loaded, isEmpty);
      expect(project.polled, isEmpty);

      _sent.clear();
      await leaveMidRun(tester, openTrip: null);
      expect(project.loaded, isEmpty);
      expect(project.polled, isEmpty);
    });

    testWidgets('a refused prepare call shows the server message, no reload',
        (tester) async {
      _prepareStatus = 402;
      _prepareBody = {'detail': 'Storage limit reached'};
      await pump(tester, steps: [_step()]);
      await openMenu(tester);
      await tester.tap(find.text('Re-sync photos'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));

      expect(find.text('Storage limit reached'), findsOneWidget);
      expect(_posts('/photos/from-url'), isEmpty);
      expect(project.loaded, isEmpty);
      expect(project.polled, isEmpty);
    });
  });
}
