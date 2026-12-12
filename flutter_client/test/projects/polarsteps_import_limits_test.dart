/// A Polarsteps import that meets a plan limit (#716, Decisions 6 and 7 of
/// docs/plans/LIMIT_FEEDBACK_PLAN.md): it stops at an account-level refusal,
/// groups the steps outside the plan's days, waits for its photos, says what
/// it left out in words — never the exception's text, never the server's
/// `detail` to someone who does not pay — opens one sheet, and can be
/// completed without importing a step the user had deselected.
library;

import 'dart:convert';
import 'dart:math' as math;

import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:provider/provider.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/billing/plan_picker.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/polarsteps_import_notifier.dart';
import 'package:traxjourney_client/src/projects/polarsteps_import_screen.dart';
import 'package:traxjourney_client/src/projects/trip_import_signal.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';

/// Written to the payer; never shown to anyone by these flows.
const _detail = 'Your plan covers 1 GB of photos. Upgrade for more.';

/// The owner dialog's title (owner_limit_dialog.dart).
const _ownerTitle = 'Trip owner’s limit';

Map<String, Object?> _quota(String resource, {int? accountId}) => {
      'detail': _detail,
      'code': 'quota_exceeded',
      'resource': resource,
      'plan': 'free',
      'limit': 30,
      'used': 30,
      'needed': 31,
      'account_id': ?accountId,
    };

http.Response _json(int status, Object? body) => http.Response(
    jsonEncode(body), status,
    headers: {'content-type': 'application/json'});

String _jwt({required int sub}) {
  String part(Map<String, Object> m) =>
      base64Url.encode(utf8.encode(jsonEncode(m))).replaceAll('=', '');
  return '${part({'alg': 'none'})}.${part({'sub': '$sub'})}.sig';
}

Map<String, Object?> _summary({
  int pending = 0,
  int leftOut = 0,
  Map<String, Object?> memories = const {},
  Map<String, Object?>? quota,
}) =>
    {
      'pending': pending,
      'left_out': leftOut,
      'memories': memories,
      'quota': ?quota,
    };

Map<String, dynamic> _step(int id,
        {int photos = 0, bool imported = false, int? memoryId}) =>
    {
      'id': id,
      'name': 'Step $id',
      'date': '2024-01-${id.toString().padLeft(2, '0')}',
      'already_imported': imported,
      'memory_id': ?memoryId,
      'photos': [
        for (var i = 0; i < photos; i++)
          {'url': 'https://example.com/$id-$i.jpg', 'thumb_url': ''},
      ],
    };

Map<String, dynamic> _body(http.Request r) =>
    jsonDecode(r.body) as Map<String, dynamic>;

/// A fake API: every request is recorded; each answer can be set per test.
class _Server {
  final List<http.Request> sent = [];

  /// The answer to a memory POST for a step id; null → 201 with a new id.
  http.Response? Function(int stepId) memory = (_) => null;

  /// The answer to a photo post; null → 202.
  http.Response? Function(String memoryId) photo = (_) => null;

  /// Fetch summaries, answered in turn, the last one repeating; none → 404
  /// (an older server).
  List<Map<String, Object?>> _summaries = [];
  int _summaryReads = 0;
  set summaries(List<Map<String, Object?>> value) {
    _summaries = value;
    _summaryReads = 0;
  }

  /// The steps listing the completion reloads.
  List<Map<String, dynamic>> listing = [];
  int listingStatus = 200;

  /// The signed-in account.
  int sub = 1;

  int _nextMemory = 100;

  late final ApiClient client =
      ApiClient(baseUrl: '', httpClient: MockClient(_handle))
        ..setToken(_jwt(sub: sub));

  Future<http.Response> _handle(http.Request req) async {
    sent.add(req);
    final path = req.url.path;
    if (path == '/api/polarsteps/trips') {
      return _json(200, [
        {'id': 1, 'name': 'Lisbon', 'steps_count': 4}
      ]);
    }
    if (path == '/api/projects/Trip/meta') return _json(200, {'owner_id': 1});
    if (path == '/api/projects/Trip/photo-fetches') {
      if (_summaries.isEmpty) return _json(404, {'detail': 'Not Found'});
      return _json(200,
          _summaries[math.min(_summaryReads++, _summaries.length - 1)]);
    }
    if (path == '/api/polarsteps/trips/1/steps') {
      return listingStatus == 200
          ? _json(200, listing)
          : _json(listingStatus, {'detail': 'down'});
    }
    if (req.method == 'POST' && path == '/api/memories/') {
      final stepId = _body(req)['polarsteps_step_id'] as int;
      return memory(stepId) ?? _json(201, {'id': _nextMemory++});
    }
    if (path.endsWith('/photos/from-url')) {
      return photo(req.url.pathSegments[2]) ?? _json(202, {});
    }
    if (path.endsWith('/photos/resync')) return _json(200, {'ok': true});
    return _json(404, {'detail': 'unexpected $path'});
  }

  List<http.Request> posts(String suffix) => sent
      .where((r) => r.method == 'POST' && r.url.path.endsWith(suffix))
      .toList();

  int get summaryReads => sent
      .where((r) => r.url.path == '/api/projects/Trip/photo-fetches')
      .length;
}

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

late PolarstepsImportNotifier notifier;
late _RecordingProject _project;

/// Opens the import screen over a trip screen, through a router as the app
/// does, with [steps] listed and [selected] of them ticked (all by default),
/// or — [chooseTrip] — with no Polarsteps trip chosen yet.
Future<void> _pumpScreen(
  WidgetTester tester,
  _Server server, {
  List<Map<String, dynamic>> steps = const [],
  Set<int>? selected,
  bool chooseTrip = false,
  Duration interval = const Duration(seconds: 3),
  Duration ceiling = const Duration(minutes: 5),
}) async {
  tester.view.physicalSize = const Size(700, 1400);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  final previous = api;
  api = server.client;
  addTearDown(() => api = previous);

  notifier = PolarstepsImportNotifier(
      client: server.client,
      photoWaitInterval: interval,
      photoWaitCeiling: ceiling);
  if (!chooseTrip) {
    notifier
      ..selectedTrip = {'id': 1, 'name': 'Lisbon'}
      ..steps = steps
      ..selectedStepIds
          .addAll(selected ?? {for (final s in steps) s['id'] as int});
  }
  _project = _RecordingProject();
  final router = GoRouter(initialLocation: '/', routes: [
    GoRoute(
        path: '/',
        builder: (_, _) => const Scaffold(body: Text('trip screen'))),
    GoRoute(
      path: '/import',
      builder: (_, _) => MultiProvider(
        providers: [
          ChangeNotifierProvider<PolarstepsImportNotifier>(
              create: (_) => notifier),
          ChangeNotifierProvider<ProjectNotifier>.value(value: _project),
        ],
        child: const PolarstepsImportScreen(tripId: 'Trip'),
      ),
    ),
  ]);
  await tester.pumpWidget(MaterialApp.router(routerConfig: router));
  router.push('/import');
  await _settle(tester);
}

/// Bounded: the plan picker and the wait's progress never settle.
Future<void> _settle(WidgetTester tester) async {
  for (var i = 0; i < 12; i++) {
    await tester.pump(const Duration(milliseconds: 50));
  }
}

Future<void> _tap(WidgetTester tester, Finder finder) async {
  await tester.tap(finder);
  await _settle(tester);
}

Future<void> _closeSheet(WidgetTester tester) async {
  Navigator.of(tester.element(find.byType(PlanPicker))).pop();
  await _settle(tester);
}

/// No raw exception text and no server `detail` anywhere on screen.
void _expectNoRawText() {
  expect(find.textContaining('ApiException'), findsNothing);
  expect(find.textContaining('Exception'), findsNothing);
  expect(find.textContaining(_detail), findsNothing);
  expect(find.textContaining('quota_exceeded'), findsNothing);
}

void main() {
  testWidgets(
      'an account already over its plan: the first batch is refused, nothing '
      'further starts, one sheet', (tester) async {
    final server = _Server()
      ..memory = ((_) => _json(402, _quota('storage')))
      ..summaries = [_summary()];
    await _pumpScreen(tester, server,
        steps: [for (var i = 1; i <= 10; i++) _step(i)]);

    await _tap(tester, find.text('Import 10 steps'));

    // Batches are 8: the first is refused, the second never starts.
    expect(server.posts('/api/memories/'), hasLength(8));
    expect(notifier.stepsNotStarted, 2);
    expect(notifier.stoppedAtLimit, isTrue);
    expect(find.text('No memories were added.'), findsOneWidget);
    expect(
        find.text('10 steps were not imported. Your photo storage is full.'),
        findsOneWidget);
    expect(find.byType(PlanPicker), findsOneWidget);
    _expectNoRawText();
    // The steps never started stay selected, with no failure entry.
    expect(notifier.selectedStepIds, hasLength(10));
    expect(notifier.failedSteps, hasLength(8));

    await _closeSheet(tester);
    expect(find.byType(PlanPicker), findsNothing);
    expect(find.text('Complete the import'), findsOneWidget);
    _expectNoRawText();
  });

  testWidgets(
      'storage running out during the photos: waits while pending, then says '
      '4 photos were left out, one sheet, then Complete the import',
      (tester) async {
    final server = _Server()
      ..summaries = [
        _summary(pending: 4),
        _summary(
          leftOut: 4,
          memories: {
            '100': {'pending': 0, 'left_out': 2},
            '101': {'pending': 0, 'left_out': 2},
          },
          quota: _quota('storage', accountId: 1),
        ),
      ];
    await _pumpScreen(tester, server,
        steps: [_step(1, photos: 2), _step(2, photos: 2)]);

    await _tap(tester, find.text('Import 2 steps'));

    expect(find.text('Fetching photos: 4 still to fetch…'), findsOneWidget);
    expect(find.text('Close'), findsOneWidget);
    expect(find.byType(PlanPicker), findsNothing);
    expect(_project.loaded, hasLength(1));
    expect(_project.polled, hasLength(1));

    await tester.pump(const Duration(seconds: 3));
    await _settle(tester);

    expect(find.text('2 memories added.'), findsOneWidget);
    expect(find.text('4 photos were left out. Your photo storage is full.'),
        findsOneWidget);
    expect(find.byType(PlanPicker), findsOneWidget);
    _expectNoRawText();

    await _closeSheet(tester);
    expect(find.byType(PlanPicker), findsNothing);
    expect(find.text('Complete the import'), findsOneWidget);
  });

  group('Complete the import', () {
    /// A run where step 3 failed and step 4 was deselected, after which the
    /// server holds 2 photos of memory 100 (step 1) as left out.
    Future<_Server> runThatLeftThingsOut(WidgetTester tester) async {
      var refuseStep3 = true;
      final server = _Server()
        ..memory = ((step) => step == 3 && refuseStep3
            ? _json(400, {'detail': 'Bad step'})
            : null)
        ..summaries = [
          _summary(
            leftOut: 2,
            memories: {
              '100': {'pending': 0, 'left_out': 2},
            },
            quota: _quota('storage'),
          ),
        ];
      await _pumpScreen(tester, server,
          steps: [
            _step(1, photos: 2),
            _step(2, photos: 1),
            _step(3),
            _step(4),
          ],
          selected: {1, 2, 3});
      await _tap(tester, find.text('Import 3 steps'));
      expect(find.byType(PlanPicker), findsOneWidget);
      await _closeSheet(tester);
      expect(find.text('Complete the import'), findsOneWidget);
      refuseStep3 = false;
      // The listing now names the memories steps 1 and 2 became.
      server.listing = [
        _step(1, photos: 2, imported: true, memoryId: 100),
        _step(2, photos: 1, imported: true, memoryId: 101),
        _step(3),
        _step(4),
      ];
      return server;
    }

    testWidgets(
        'straight after the run: reloads the listing, re-syncs exactly the '
        'memories with photos left out, imports the selected steps only',
        (tester) async {
      final server = await runThatLeftThingsOut(tester);
      final before = server.sent.length;
      // The completion reads which memories have photos left out, then its
      // own photos are fetched and nothing is left out.
      server.summaries = [
        _summary(
          leftOut: 2,
          memories: {
            '100': {'pending': 0, 'left_out': 2},
          },
          quota: _quota('storage'),
        ),
        _summary(),
      ];

      await _tap(tester, find.text('Complete the import'));

      final completion = server.sent.sublist(before);
      final listingAt = completion
          .indexWhere((r) => r.url.path == '/api/polarsteps/trips/1/steps');
      final resyncs = completion
          .where((r) => r.url.path.endsWith('/photos/resync'))
          .toList();
      expect(listingAt, isNot(-1));
      expect(resyncs.map((r) => r.url.path),
          ['/api/memories/100/photos/resync']);
      expect(_body(resyncs.single), {'mode': 'merge'});
      expect(completion.indexOf(resyncs.single), greaterThan(listingAt));
      // Step 1's photos posted again, with rerank (merge).
      final photoPosts = completion
          .where((r) => r.url.path == '/api/memories/100/photos/from-url')
          .toList();
      expect(photoPosts, hasLength(2));
      // Step 3 imported; step 4, deselected, stays out.
      final memoryPosts = completion
          .where((r) => r.method == 'POST' && r.url.path == '/api/memories/')
          .map((r) => _body(r)['polarsteps_step_id'])
          .toList();
      expect(memoryPosts, [3]);
      expect(server.posts('/api/memories/').map((r) => _body(r)['polarsteps_step_id']),
          isNot(contains(4)));
      // A clean completion: back to the trip.
      expect(find.text('trip screen'), findsOneWidget);
    });

    testWidgets('a failed reload starts nothing, says so and keeps the action',
        (tester) async {
      final server = await runThatLeftThingsOut(tester);
      server.listingStatus = 500;
      final before = server.sent.length;

      await _tap(tester, find.text('Complete the import'));

      final writes =
          server.sent.sublist(before).where((r) => r.method == 'POST');
      expect(writes, isEmpty);
      expect(find.textContaining('could not be reloaded'), findsOneWidget);
      expect(find.text('Complete the import'), findsOneWidget);
      // The selection is untouched.
      expect(notifier.selectedStepIds, {1, 2, 3});
      _expectNoRawText();
    });

    test(
        'on a later visit, with no import run here: re-syncs the imported '
        'steps only, creates no memory, and keeps the pre-selection (I1-1)',
        () async {
      final leftOut = _summary(
        leftOut: 2,
        memories: {
          '100': {'pending': 0, 'left_out': 2},
        },
        quota: _quota('storage', accountId: 1),
      );
      // Read when the trip is chosen, then by the completion.
      final server = _Server()
        ..summaries = [leftOut, leftOut, _summary()]
        ..listing = [
          _step(1, photos: 2, imported: true, memoryId: 100),
          _step(2, photos: 1, imported: true, memoryId: 101),
          _step(3, photos: 1),
          _step(4),
        ];
      const ref = ProjectRef(id: 'Trip', name: 'Trip', ownerId: 1);
      final n = PolarstepsImportNotifier(client: server.client)
        ..projectRef = ref;
      addTearDown(n.dispose);

      await n.selectTrip({'id': 1, 'name': 'Lisbon'});
      // The screen's ordinary pre-selection: every step not yet imported.
      expect(n.selectedStepIds, {3, 4});
      expect(n.canCompleteImport, isTrue);
      final before = server.sent.length;

      expect(await n.completeImport(ref), isTrue);

      final completion = server.sent.sublist(before);
      expect(
          completion
              .where((r) => r.url.path.endsWith('/photos/resync'))
              .map((r) => r.url.path),
          ['/api/memories/100/photos/resync']);
      expect(
          completion.where(
              (r) => r.method == 'POST' && r.url.path == '/api/memories/'),
          isEmpty);
      expect(n.lastRunAdded, 0);
      expect(n.stepsNotStarted, 0);
      // Still there for the import button, as before the tap.
      expect(n.selectedStepIds, {3, 4});
    });
  });

  testWidgets(
      'a later visit offers it once the Polarsteps trip is chosen; a summary '
      'with nothing left out removes it', (tester) async {
    final server = _Server()
      ..summaries = [
        _summary(
          leftOut: 3,
          memories: {
            '100': {'pending': 0, 'left_out': 3},
          },
          quota: _quota('storage', accountId: 1),
        ),
      ]
      ..listing = [_step(1, photos: 3, imported: true, memoryId: 100)];
    await _pumpScreen(tester, server, chooseTrip: true);

    // Not before the trip is chosen.
    expect(find.text('Lisbon'), findsOneWidget);
    expect(find.text('Complete the import'), findsNothing);
    expect(server.summaryReads, 0);

    await _tap(tester, find.text('Lisbon'));

    expect(
        find.text(
            '3 photos from your import were left out: photo storage is full.'),
        findsOneWidget);
    expect(find.text('Complete the import'), findsOneWidget);
    // Offered, never started on its own.
    expect(server.posts('/photos/resync'), isEmpty);

    server.summaries = [_summary()];
    notifier.refreshFetchSummary(ProjectRef.fromUrl('Trip'));
    await _settle(tester);

    expect(find.text('Complete the import'), findsNothing);
    expect(find.textContaining('left out'), findsNothing);
  });

  testWidgets(
      'a trip already longer than the plan covers: the run stops at the '
      'first batch, with one sentence (#732)', (tester) async {
    final server = _Server()
      ..memory = ((_) => _json(402, {
            ..._quota('trip_days'),
            'limit': 100,
            'used': 120,
            'needed': 120,
          }))
      ..summaries = [_summary()];
    await _pumpScreen(tester, server,
        steps: [for (var i = 1; i <= 10; i++) _step(i)]);

    await _tap(tester, find.text('Import 10 steps'));

    expect(server.posts('/api/memories/'), hasLength(8));
    expect(notifier.stepsNotStarted, 2);
    expect(notifier.stoppedAtLimit, isTrue);
    expect(
        find.text('10 steps were not imported. This trip is longer than your '
            'plan covers.'),
        findsOneWidget);
    expect(find.textContaining('outside the days'), findsNothing);
    expect(find.byType(PlanPicker), findsOneWidget);
    _expectNoRawText();
  });

  testWidgets(
      'a run that added memories says so once, app-wide; a run that added '
      'nothing says nothing (#730)', (tester) async {
    final changed = <ProjectRef?>[];
    void listen() => changed.add(tripImportSignal.last);
    tripImportSignal.addListener(listen);
    addTearDown(() => tripImportSignal.removeListener(listen));

    final refused = _Server()
      ..memory = ((_) => _json(402, _quota('storage')))
      ..summaries = [_summary()];
    await _pumpScreen(tester, refused, steps: [_step(1), _step(2)]);
    await _tap(tester, find.text('Import 2 steps'));
    expect(changed, isEmpty);
    await _closeSheet(tester);

    final partly = _Server()
      ..memory = ((step) => step == 2 ? _json(402, _quota('trip_days')) : null)
      ..summaries = [_summary()];
    await _pumpScreen(tester, partly, steps: [_step(1), _step(2)]);
    await _tap(tester, find.text('Import 2 steps'));
    expect(changed, hasLength(1));
    expect(changed.single?.id, 'Trip');
  });

  testWidgets(
      'trip_days refusals: the run goes on and the steps are grouped under '
      'one line', (tester) async {
    final server = _Server()
      ..memory = ((step) =>
          step == 2 || step == 3 ? _json(402, _quota('trip_days')) : null)
      ..summaries = [_summary()];
    await _pumpScreen(tester, server,
        steps: [_step(1), _step(2), _step(3), _step(4)]);

    await _tap(tester, find.text('Import 4 steps'));

    expect(server.posts('/api/memories/'), hasLength(4));
    expect(notifier.stoppedAtLimit, isFalse);
    expect(find.text('2 memories added.'), findsOneWidget);
    expect(
        find.text('2 steps were not imported: outside the days your plan '
            'covers.'),
        findsOneWidget);
    expect(find.textContaining('could not be imported'), findsNothing);
    expect(find.byType(PlanPicker), findsOneWidget);
    _expectNoRawText();
  });

  testWidgets(
      'a companion refused by the owner\'s plan gets the owner dialog, and no '
      'detail text', (tester) async {
    final server = _Server()
      ..memory = ((_) => _json(402, _quota('storage', accountId: 2)))
      ..summaries = [_summary()];
    await _pumpScreen(tester, server, steps: [_step(1), _step(2)]);

    await _tap(tester, find.text('Import 2 steps'));

    expect(find.text(_ownerTitle), findsOneWidget);
    expect(find.byType(PlanPicker), findsNothing);
    expect(
        find.text('2 steps were not imported. The trip owner has reached a '
            'limit of their plan. Their plan\'s photo storage is full.'),
        findsOneWidget);
    expect(find.textContaining('Your photo storage'), findsNothing);
    _expectNoRawText();
  });

  testWidgets(
      'an older server (404 on the summary, no account_id): the flow completes '
      'with what the run itself saw', (tester) async {
    final server = _Server()..photo = ((_) => _json(402, _quota('storage')));
    await _pumpScreen(tester, server,
        steps: [_step(1, photos: 2), _step(2, photos: 2)]);

    await _tap(tester, find.text('Import 2 steps'));

    expect(notifier.fetchSummaryUnavailable, isTrue);
    expect(find.textContaining('Fetching photos'), findsNothing);
    expect(find.text('2 memories added.'), findsOneWidget);
    expect(find.text('4 photos were left out. Your photo storage is full.'),
        findsOneWidget);
    expect(find.byType(PlanPicker), findsOneWidget);
    _expectNoRawText();
    await _closeSheet(tester);
    // Without the server's record there is nothing it could complete.
    expect(find.text('Complete the import'), findsNothing);
  });

  testWidgets(
      'still pending at the ceiling: says photos are still being fetched and '
      'stops waiting', (tester) async {
    final server = _Server()..summaries = [_summary(pending: 2)];
    await _pumpScreen(tester, server,
        steps: [_step(1, photos: 2)],
        interval: const Duration(seconds: 1),
        ceiling: const Duration(seconds: 3));

    await _tap(tester, find.text('Import 1 step'));
    expect(find.text('Fetching photos: 2 still to fetch…'), findsOneWidget);
    for (var i = 0; i < 3; i++) {
      await tester.pump(const Duration(seconds: 1));
    }
    await _settle(tester);

    expect(find.textContaining('still being fetched'), findsOneWidget);
    final reads = server.summaryReads;
    await tester.pump(const Duration(seconds: 5));
    expect(server.summaryReads, reads);
  });

  testWidgets('Close leaves the wait: no result, no sheet, no further read',
      (tester) async {
    final server = _Server()
      ..summaries = [
        _summary(pending: 2),
        _summary(leftOut: 2, quota: _quota('storage')),
      ];
    await _pumpScreen(tester, server, steps: [_step(1, photos: 2)]);

    await _tap(tester, find.text('Import 1 step'));
    await _tap(tester, find.text('Close'));

    expect(find.text('trip screen'), findsOneWidget);
    final reads = server.summaryReads;
    await tester.pump(const Duration(seconds: 10));
    await _settle(tester);
    expect(server.summaryReads, reads);
    expect(find.byType(PlanPicker), findsNothing);
  });

  test('a refused re-sync hands its refusal back instead of the detail',
      () async {
    final client = ApiClient(
        baseUrl: '',
        httpClient: MockClient((req) async =>
            req.url.path.endsWith('/photos/resync')
                ? _json(402, _quota('storage', accountId: 2))
                : _json(202, {})));
    final n = PolarstepsImportNotifier(client: client);

    final out = await n.resyncStepPhotos(
        _step(1, photos: 2, imported: true, memoryId: 100),
        replace: false);

    expect(out.prepared, isFalse);
    expect(out.message, isNull);
    expect(out.quota?.resource, 'storage');
    expect(out.quota?.accountId, 2);
  });
}
