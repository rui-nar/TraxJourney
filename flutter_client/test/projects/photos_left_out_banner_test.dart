/// The trip screens' "photos left out" banner and the photo polling's use of
/// the fetch summary (#716, Decision 7 of docs/plans/LIMIT_FEEDBACK_PLAN.md).
library;

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/photos_left_out_banner.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/projects/trip_import_signal.dart';
import 'package:traxjourney_client/src/projects/view_screen.dart';

const _detail = 'Your plan covers 1 GB of photos. Upgrade for more.';

const _summaryPath = '/api/projects/Trip/photo-fetches';

Map<String, Object?> _summary({
  int pending = 0,
  int leftOut = 0,
  int? quotaAccount,
  bool quota = true,
}) =>
    {
      'pending': pending,
      'left_out': leftOut,
      'memories': leftOut > 0
          ? {
              '100': {'pending': 0, 'left_out': leftOut}
            }
          : {},
      if (quota && leftOut > 0)
        'quota': {
          'detail': _detail,
          'code': 'quota_exceeded',
          'resource': 'storage',
          'plan': 'free',
          'limit': 1000,
          'used': 990,
          'needed': 1020,
          'account_id': ?quotaAccount,
        },
    };

String _jwt({required int sub}) {
  String part(Map<String, Object> m) =>
      base64Url.encode(utf8.encode(jsonEncode(m))).replaceAll('=', '');
  return '${part({'alg': 'none'})}.${part({'sub': '$sub'})}.sig';
}

/// Swaps the global client for one whose summary answers are [answers], in
/// turn, the last repeating; returns the paths read.
List<String> _serve(List<http.Response Function()> answers) {
  final reads = <String>[];
  var i = 0;
  final previous = api;
  addTearDown(() => api = previous);
  api = ApiClient(
      baseUrl: '',
      httpClient: MockClient((req) async {
        reads.add(req.url.path);
        if (req.url.path != _summaryPath) return http.Response('{}', 404);
        final answer = answers[i < answers.length ? i : answers.length - 1];
        i++;
        return answer();
      }))
    ..setToken(_jwt(sub: 1));
  return reads;
}

http.Response Function() _ok(Map<String, Object?> body) =>
    () => http.Response(jsonEncode(body), 200,
        headers: {'content-type': 'application/json'});

ProjectNotifier _notifier(String role) => ProjectNotifier(ProjectService())
  ..ref = ProjectRef(id: 'Trip', name: 'Trip', ownerId: 1, role: role);

class _Calls {
  int complete = 0;
  int plans = 0;
}

Future<_Calls> _pumpBanner(WidgetTester tester, ProjectNotifier n) async {
  final calls = _Calls();
  await tester.pumpWidget(MaterialApp(
    home: Scaffold(
      body: Column(children: [
        PhotosLeftOutBanner(
          notifier: n,
          onCompleteImport: (_) async => calls.complete++,
          onSeePlans: (_, _) async => calls.plans++,
        ),
      ]),
    ),
  ));
  await tester.pump();
  await tester.pump();
  return calls;
}

class _PhotoPollService extends ProjectService {
  int calls = 0;

  @override
  Future<Map<String, List<String>>> getMemoryPhotos(ProjectRef ref) async {
    calls++;
    return const {};
  }
}

void main() {
  group('banner', () {
    testWidgets('the payer sees the count, See plans and Complete the import',
        (tester) async {
      _serve([_ok(_summary(leftOut: 4, quotaAccount: 1))]);
      final n = _notifier('owner');
      addTearDown(n.dispose);
      final calls = await _pumpBanner(tester, n);

      expect(
          find.text(
              '4 photos from your import were left out: photo storage is full.'),
          findsOneWidget);
      expect(find.text('See plans'), findsOneWidget);
      await tester.tap(find.text('Complete the import'));
      await tester.pump();
      expect(calls.complete, 1);
      await tester.tap(find.text('See plans'));
      await tester.pump();
      expect(calls.plans, 1);
    });

    testWidgets(
        'an editor who does not pay sees the owner line, no See plans, no '
        'detail', (tester) async {
      _serve([_ok(_summary(leftOut: 2, quotaAccount: 7))]);
      final n = _notifier('editor');
      addTearDown(n.dispose);
      await _pumpBanner(tester, n);

      expect(
          find.text('2 photos from your import were left out. The trip owner '
              'has reached a limit of their plan. Their plan\'s photo storage '
              'is full.'),
          findsOneWidget);
      expect(find.text('See plans'), findsNothing);
      expect(find.text('Complete the import'), findsOneWidget);
      expect(find.textContaining(_detail), findsNothing);
    });

    testWidgets('someone who cannot edit sees nothing, and nothing is read',
        (tester) async {
      final reads = _serve([_ok(_summary(leftOut: 4, quotaAccount: 1))]);
      final n = _notifier('viewer');
      addTearDown(n.dispose);
      await _pumpBanner(tester, n);

      expect(find.byType(MaterialBanner), findsNothing);
      expect(reads, isEmpty);
    });

    testWidgets('a role not known yet reads nothing until the load says it',
        (tester) async {
      final reads = _serve([_ok(_summary(leftOut: 1))]);
      final n = ProjectNotifier(ProjectService())
        ..ref = ProjectRef.fromUrl('Trip');
      addTearDown(n.dispose);
      await _pumpBanner(tester, n);
      expect(reads, isEmpty);

      // As a load ends: the role is known, and the notifier notifies.
      n.ref = const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');
      n.dismissOfflineBanner();
      await tester.pump();
      await tester.pump();
      expect(reads, [_summaryPath]);
      expect(find.text('1 photo from your import was left out: photo storage '
          'is full.'), findsOneWidget);
    });

    testWidgets('a summary with nothing left out removes it', (tester) async {
      _serve([
        _ok(_summary(leftOut: 4, quotaAccount: 1)),
        _ok(_summary()),
      ]);
      final n = _notifier('owner');
      addTearDown(n.dispose);
      await _pumpBanner(tester, n);
      expect(find.byType(MaterialBanner), findsOneWidget);

      n.readPhotoFetchSummary();
      await tester.pump();
      await tester.pump();

      expect(find.byType(MaterialBanner), findsNothing);
    });

    testWidgets('room again: the count stays, without a reason or See plans',
        (tester) async {
      _serve([_ok(_summary(leftOut: 3, quota: false))]);
      final n = _notifier('owner');
      addTearDown(n.dispose);
      await _pumpBanner(tester, n);

      expect(find.text('3 photos from your import were left out.'),
          findsOneWidget);
      expect(find.text('See plans'), findsNothing);
      expect(find.text('Complete the import'), findsOneWidget);
    });

    /// The view screen's own notifier under the banner, with an import
    /// screen that only goes back.
    Future<ViewProjectNotifier> pumpViewWithImportRoute(
        WidgetTester tester) async {
      final n = ViewProjectNotifier()
        ..ref = const ProjectRef(
            id: 'Trip', name: 'Trip', ownerId: 1, role: 'owner');
      final router = GoRouter(initialLocation: '/', routes: [
        GoRoute(
          path: '/',
          builder: (_, _) => Scaffold(
            body: Column(children: [PhotosLeftOutBanner(notifier: n)]),
          ),
        ),
        GoRoute(
          path: '/polarsteps-import',
          builder: (context, _) => Scaffold(
            body: TextButton(
                onPressed: () => context.pop(), child: const Text('Done')),
          ),
        ),
      ]);
      await tester.pumpWidget(MaterialApp.router(routerConfig: router));
      await tester.pump();
      await tester.pump();
      return n;
    }

    const metaPath = '/api/projects/Trip/meta';
    const trip = ProjectRef(id: 'Trip', name: 'Trip');

    testWidgets(
        'on the view screen, going to the import screen and back without '
        'importing reloads nothing (#730)', (tester) async {
      final reads = _serve([_ok(_summary(leftOut: 4, quotaAccount: 1))]);
      final n = await pumpViewWithImportRoute(tester);

      await tester.tap(find.text('Complete the import'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Done'));
      await tester.pumpAndSettle();

      expect(reads, isNot(contains(metaPath)));

      n.dispose();
      await tester.pump(const Duration(seconds: 30));
    });

    testWidgets(
        'on the view screen, the trip reloads and polls for its photos when '
        'an import says it changed it — after the import screen was left '
        '(#730, I1-2)', (tester) async {
      final reads = _serve([_ok(_summary(leftOut: 4, quotaAccount: 1))]);
      final n = await pumpViewWithImportRoute(tester);

      await tester.tap(find.text('Complete the import'));
      await tester.pumpAndSettle();
      // Back while the run is still going: nothing to show yet.
      await tester.tap(find.text('Done'));
      await tester.pumpAndSettle();
      expect(reads, isNot(contains(metaPath)));
      final before = reads.where((p) => p == _summaryPath).length;

      // The run ends.
      tripImportSignal.finished(trip);
      await tester.pump();
      await tester.pump();

      expect(reads.where((p) => p == metaPath), hasLength(1));
      // The photo polling reads the summary on its first tick.
      await tester.pump(const Duration(seconds: 3));
      await tester.pump();
      expect(reads.where((p) => p == _summaryPath).length,
          greaterThan(before));

      n.dispose();
      await tester.pump(const Duration(seconds: 30));
    });

    testWidgets(
        'an import into another trip, or one that ends after the view was '
        'closed, reloads nothing', (tester) async {
      final reads = _serve([_ok(_summary(leftOut: 4, quotaAccount: 1))]);
      final n = await pumpViewWithImportRoute(tester);

      tripImportSignal.finished(const ProjectRef(id: 'Other', name: 'Other'));
      await tester.pump();
      expect(reads, isNot(contains(metaPath)));

      n.dispose();
      tripImportSignal.finished(trip);
      await tester.pump(const Duration(seconds: 30));
      expect(reads, isNot(contains(metaPath)));
    });

    testWidgets('a failed or missing summary shows nothing', (tester) async {
      _serve([() => http.Response('boom', 500)]);
      final n = _notifier('owner');
      addTearDown(n.dispose);
      await _pumpBanner(tester, n);
      expect(find.byType(MaterialBanner), findsNothing);

      _serve([() => http.Response('{"detail":"Not Found"}', 404)]);
      final m = _notifier('owner');
      addTearDown(m.dispose);
      await _pumpBanner(tester, m);
      expect(find.byType(MaterialBanner), findsNothing);
    });
  });

  group('photo polling', () {
    test('stops at the tick whose summary has nothing pending, and keeps it',
        () async {
      _serve([
        _ok(_summary(pending: 3)),
        _ok(_summary(pending: 0, leftOut: 2, quotaAccount: 1)),
      ]);
      final service = _PhotoPollService();
      final n = ProjectNotifier(service)
        ..ref = const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');
      addTearDown(n.dispose);

      n.startPhotoPolling(n.ref!,
          interval: const Duration(milliseconds: 5), maxTicks: 50);
      await Future.delayed(const Duration(milliseconds: 300));

      // Two ticks: pending, then none. The photos are fetched on both, after
      // each summary read.
      expect(service.calls, 2);
      expect(n.photoFetchSummary?.leftOut, 2);
      expect(n.photoFetchSummary?.pending, 0);
    });

    test('an older server (404) keeps the full budget, and no summary',
        () async {
      _serve([() => http.Response('{"detail":"Not Found"}', 404)]);
      final service = _PhotoPollService();
      final n = ProjectNotifier(service)
        ..ref = const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');
      addTearDown(n.dispose);

      n.startPhotoPolling(n.ref!,
          interval: const Duration(milliseconds: 5), maxTicks: 4);
      await Future.delayed(const Duration(milliseconds: 300));

      expect(service.calls, 4);
      expect(n.photoFetchSummary, isNull);
    });

    test('a summary read for another trip is not kept', () async {
      _serve([_ok(_summary(leftOut: 2))]);
      final n = ProjectNotifier(ProjectService())
        ..ref = const ProjectRef(id: 'Other', name: 'Other', role: 'owner');
      addTearDown(n.dispose);

      await n.readPhotoFetchSummary(
          const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner'));

      expect(n.photoFetchSummary, isNull);
    });
  });
}
