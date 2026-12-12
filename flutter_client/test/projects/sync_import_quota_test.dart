/// The "new activities found" auto-sync dialog hits the same /activities
/// endpoint as the manual Strava import screen, so a quota refusal there must
/// be parsed the same way (issue #192) — not left as a raw exception string.
library;

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:provider/provider.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/billing/plan_picker.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/sync_import_dialog.dart';
import 'package:traxjourney_client/src/projects/sync_import_notifier.dart';

const _ref = ProjectRef(id: 'Trip 1', name: 'Trip 1', role: 'owner');

final _quotaBody = jsonEncode({
  'detail': 'That would make this trip 27 days long, and your plan covers '
      '10. Upgrade for longer trips.',
  'code': 'quota_exceeded',
  'resource': 'trip_days',
  'plan': 'free',
  'limit': 10,
  'used': 10,
  'needed': 27,
});

SyncImportNotifier _notifierWith(MockClient mock) => SyncImportNotifier(
      stravaActivities: [
        {'id': 1, 'name': 'Ride', 'type': 'Ride'},
      ],
      psSteps: const [],
      apiClient: ApiClient(baseUrl: '', httpClient: mock),
    );

void main() {
  group('importSelected — Strava batch', () {
    test('a 402 quota refusal is parsed into quotaError, not error', () async {
      final mock = MockClient((req) async => http.Response(_quotaBody, 402));
      final notifier = _notifierWith(mock);

      final created = await notifier.importSelected(_ref);

      expect(created, 0);
      expect(notifier.error, isNull);
      expect(notifier.quotaError, isNotNull);
      expect(notifier.quotaError!.resource, 'trip_days');
    });

    test('takeQuotaError clears it — one refusal, one prompt', () async {
      final mock = MockClient((req) async => http.Response(_quotaBody, 402));
      final notifier = _notifierWith(mock);
      await notifier.importSelected(_ref);

      expect(notifier.takeQuotaError(), isNotNull);
      expect(notifier.takeQuotaError(), isNull);
    });

    test('any other failure still becomes a plain error message', () async {
      final mock = MockClient((req) async => http.Response('boom', 500));
      final notifier = _notifierWith(mock);

      await notifier.importSelected(_ref);

      expect(notifier.quotaError, isNull);
      expect(notifier.error, isNotNull);
      expect(notifier.error, isNot(contains('ApiException')));
    });
  });

  group('importSelected — Polarsteps steps (#716)', () {
    test('an account-level refusal on a memory stops the loop', () async {
      final mock = _StepServer((_) => http.Response(_storageBody, 402));
      final notifier = _psNotifier(mock);

      final created = await notifier.importSelected(_ownedRef);

      expect(created, 0);
      expect(mock.memoryPosts, 1);
      expect(notifier.quotaError?.resource, 'storage');
      expect(notifier.error, isNull);
    });

    test('each memory carries its Polarsteps step id (#728)', () async {
      final mock = _StepServer((_) => _created());
      final notifier = _psNotifier(mock);

      await notifier.importSelected(_ownedRef);

      expect([for (final b in mock.bodies) b['polarsteps_step_id']], [1, 2, 3]);
    });

    test('a trip already longer than the plan covers stops the loop (#732)',
        () async {
      final overLong = jsonEncode({
        'detail': 'This trip is 120 days long, and your plan covers 100.',
        'code': 'quota_exceeded',
        'resource': 'trip_days',
        'plan': 'free',
        'limit': 100,
        'used': 120,
        'needed': 120,
      });
      final mock = _StepServer((_) => http.Response(overLong, 402));
      final notifier = _psNotifier(mock);

      final created = await notifier.importSelected(_ownedRef);

      expect(created, 0);
      expect(mock.memoryPosts, 1);
      expect(notifier.quotaError?.resource, 'trip_days');
      expect(notifier.error, isNull);
    });

    test('a trip_days refusal does not stop it', () async {
      final mock = _StepServer((step) => step == 0
          ? http.Response(_quotaBody, 402)
          : _created());
      final notifier = _psNotifier(mock);

      final created = await notifier.importSelected(_ownedRef);

      expect(created, 2);
      expect(mock.memoryPosts, 3);
      expect(notifier.quotaError?.resource, 'trip_days');
      expect(notifier.error, isNull);
    });

    test('an account-level refusal wins over an earlier trip_days one',
        () async {
      final mock = _StepServer((step) => step == 0
          ? http.Response(_quotaBody, 402)
          : http.Response(_storageBody, 402));
      final notifier = _psNotifier(mock);

      await notifier.importSelected(_ownedRef);

      expect(mock.memoryPosts, 2);
      expect(notifier.quotaError?.resource, 'storage');
    });

    testWidgets('the dialog stops at the first refusal and opens one sheet',
        (tester) async {
      tester.view.physicalSize = const Size(900, 1400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.reset);
      final mock = _StepServer((_) => http.Response(_storageBody, 402));
      final previous = api;
      api = mock.client;
      addTearDown(() => api = previous);
      final notifier = _psNotifier(mock);

      await tester.pumpWidget(MaterialApp(
        home: Scaffold(
          body: Builder(
            builder: (context) => ElevatedButton(
              onPressed: () => showDialog<void>(
                context: context,
                builder: (_) => ChangeNotifierProvider.value(
                  value: notifier,
                  child: const SyncImportDialog(projectRef: _ownedRef),
                ),
              ),
              child: const Text('open'),
            ),
          ),
        ),
      ));
      await tester.tap(find.text('open'));
      await _settle(tester);
      await tester.tap(find.text('Import 3 items'));
      await _settle(tester);

      expect(mock.memoryPosts, 1);
      expect(find.byType(PlanPicker), findsOneWidget);
      expect(find.textContaining('ApiException'), findsNothing);

      Navigator.of(tester.element(find.byType(PlanPicker))).pop();
      await _settle(tester);
      expect(find.byType(PlanPicker), findsNothing);
    });
  });
}

const _ownedRef =
    ProjectRef(id: 'Trip 1', name: 'Trip 1', ownerId: 1, role: 'owner');

final _storageBody = jsonEncode({
  'detail': 'Your photo storage is full. Upgrade for more.',
  'code': 'quota_exceeded',
  'resource': 'storage',
  'plan': 'free',
  'limit': 1000,
  'used': 1200,
  'needed': 1201,
});

http.Response _created() => http.Response(jsonEncode({'id': 1}), 201,
    headers: {'content-type': 'application/json'});

/// Answers each memory POST (numbered from 0) with [memory]; anything else
/// — the billing catalogue the sheet asks for — with 404.
class _StepServer {
  final http.Response Function(int step) memory;
  int memoryPosts = 0;

  /// The JSON body of each memory post, in order.
  final List<Map<String, dynamic>> bodies = [];

  _StepServer(this.memory);

  late final ApiClient client = ApiClient(
      baseUrl: '',
      httpClient: MockClient((req) async {
        if (req.method == 'POST' && req.url.path == '/api/memories/') {
          bodies.add(jsonDecode(req.body) as Map<String, dynamic>);
          return memory(memoryPosts++);
        }
        return http.Response('{}', 404);
      }))
    ..setToken(_jwt(sub: 1));
}

SyncImportNotifier _psNotifier(_StepServer server) => SyncImportNotifier(
      stravaActivities: const [],
      psSteps: [
        for (var i = 1; i <= 3; i++)
          {'id': i, 'name': 'Step $i', 'date': '2024-01-0$i', 'photos': []},
      ],
      apiClient: server.client,
    );

String _jwt({required int sub}) {
  String part(Map<String, Object> m) =>
      base64Url.encode(utf8.encode(jsonEncode(m))).replaceAll('=', '');
  return '${part({'alg': 'none'})}.${part({'sub': '$sub'})}.sig';
}

Future<void> _settle(WidgetTester tester) async {
  for (var i = 0; i < 12; i++) {
    await tester.pump(const Duration(milliseconds: 50));
  }
}
