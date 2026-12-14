// The quiet rail-line hint, the "chosen line could not be drawn" notice, and
// how local state keeps them honest without a reload (issue #780, unit U4).

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:provider/provider.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/projects/activity_panel.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';

Map<String, dynamic> _line(String key, String label, double km,
        {List<int>? ids, bool shortest = false}) =>
    {
      'key': key,
      'label': label,
      'length_km': km,
      'relation_ids': ids ?? [int.parse(key.substring(1))],
      'shortest': shortest,
      'preview': '_p~iF~ps|U_ulLnnqC',
    };

final _twoLines = [
  _line('r1', 'via Champagne-Ardenne TGV', 438, shortest: true),
  _line('r2', 'via Nancy', 500),
];
final _threeLines = [..._twoLines, _line('r3', 'via Metz', 520)];

Map<String, dynamic> _segment({
  String type = 'train',
  String mode = 'rail',
  String status = 'resolved',
  bool degraded = false,
  bool edited = false,
  List<Map<String, dynamic>>? lines,
  String? drawn = 'r1',
  List<int> prefer = const [],
  bool lost = false,
}) =>
    {
      'id': 'seg-1',
      'segment_type': type,
      'label': 'Paris -> Strasbourg',
      'date': '2026-01-01',
      'start': {'lat': 48.88, 'lon': 2.36},
      'end': {'lat': 48.58, 'lon': 7.73},
      'route_mode': mode,
      'route_status': status,
      'route_degraded': degraded,
      'route_edited': edited,
      'route_polyline': jsonEncode([
        [2.36, 48.88],
        [7.73, 48.58],
      ]),
      'route_lines': lines ?? _twoLines,
      'route_line': drawn,
      'route_line_prefer': prefer,
      'route_line_lost': lost,
    };

class _Service extends ProjectService {
  final List<(String, String?, bool)> calls = [];
  Map<String, dynamic> reply = {'status': 'pending', 'route_status': 'pending'};

  @override
  Future<Map<String, dynamic>> setRouteLine(ProjectRef ref, String segId,
      {String? key, bool force = false}) async {
    calls.add((segId, key, force));
    return reply;
  }

  @override
  Future<Map<String, dynamic>> getDetailsMeta(ProjectRef ref) async =>
      {'items': const []};
}

ProjectNotifier _notifier(Map<String, dynamic> seg, [_Service? service]) {
  final n = ProjectNotifier(service ?? _Service());
  n.ref = const ProjectRef(id: 'trip', name: 'trip', role: 'owner');
  n.itemsFacetWriter.setItems([
    {'item_type': 'segment', 'segment': seg},
  ]);
  return n;
}

Future<void> _pump(WidgetTester tester, ProjectNotifier notifier,
    {double width = 1200}) async {
  tester.view.physicalSize = Size(width, 900);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  await tester.pumpWidget(
    ChangeNotifierProvider<ProjectNotifier>.value(
      value: notifier,
      child: MaterialApp(
        home: Scaffold(body: ActivityPanel(notifier: notifier)),
      ),
    ),
  );
  await tester.tap(find.byIcon(Icons.unfold_more));
  await tester.pump();
  await tester.pump();
}

const _hint = 'via Champagne-Ardenne TGV · 438 km · 1 other line ›';
final _noticeTwo = find.text('Your chosen line could not be drawn · 2 lines ›');
final _noticeNone = find.text('Your chosen line could not be drawn');

void main() {
  group('hint', () {
    testWidgets('shows with 2 lines', (tester) async {
      await _pump(tester, _notifier(_segment()));
      expect(find.text(_hint), findsOneWidget);
    });

    testWidgets('shows with 3 lines', (tester) async {
      await _pump(tester, _notifier(_segment(lines: _threeLines)));
      expect(find.text(
              'via Champagne-Ardenne TGV · 438 km · 2 other lines ›'),
          findsOneWidget);
    });

    testWidgets('is hidden with 0 or 1 lines', (tester) async {
      await _pump(tester, _notifier(_segment(lines: const [])));
      expect(find.textContaining('other line'), findsNothing);
      await _pump(
          tester, _notifier(_segment(lines: [_twoLines.first])));
      expect(find.textContaining('other line'), findsNothing);
    });

    for (final (name, seg) in <(String, Map<String, dynamic>)>[
      ('pending', _segment(status: 'pending')),
      ('degraded', _segment(degraded: true)),
      ('edited', _segment(edited: true)),
      ('great_circle with lines left over', _segment(mode: 'great_circle')),
    ]) {
      testWidgets('is hidden when $name', (tester) async {
        await _pump(tester, _notifier(seg));
        expect(find.textContaining('other line'), findsNothing);
      });
    }

    testWidgets('tapping it opens the chooser', (tester) async {
      await _pump(tester, _notifier(_segment()));
      await tester.tap(find.text(_hint));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 400));
      expect(find.text('Automatic'), findsOneWidget);
    });
  });

  group('notice', () {
    testWidgets('shows with 2 lines and opens the chooser', (tester) async {
      await _pump(tester, _notifier(_segment(prefer: [2], lost: true)));
      expect(_noticeTwo, findsOneWidget);
      expect(find.text(_hint), findsNothing); // it replaces the hint
      await tester.tap(_noticeTwo);
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 400));
      expect(find.text('Automatic'), findsOneWidget);
    });

    testWidgets('shows with no lines and does not open a chooser',
        (tester) async {
      await _pump(tester,
          _notifier(_segment(lines: const [], prefer: [2], lost: true)));
      expect(_noticeNone, findsOneWidget);
      await tester.tap(_noticeNone);
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 400));
      expect(find.text('Automatic'), findsNothing);
    });

    testWidgets('dismiss sends key null to the service', (tester) async {
      final service = _Service()..reply = {'route_status': 'resolved'};
      final n = _notifier(_segment(prefer: [2], lost: true), service);
      await _pump(tester, n);
      await tester.tap(find.byKey(const ValueKey('route_line_notice_dismiss')));
      await tester.pump();
      await tester.pump();
      expect(service.calls, [('seg-1', null, false)]);
      // A 200 clears the choice and the flag locally; the notice is gone.
      expect(_noticeTwo, findsNothing);
      expect(n.itemsFacet.items.single['segment']['route_line_prefer'], isEmpty);
    });

    for (final (name, seg) in <(String, Map<String, dynamic>)>[
      ('great_circle', _segment(mode: 'great_circle', lost: true)),
      ('edited', _segment(edited: true, lost: true)),
      ('pending', _segment(status: 'pending', lost: true)),
    ]) {
      testWidgets('is hidden when $name', (tester) async {
        await _pump(tester, _notifier(seg));
        expect(find.textContaining('could not be drawn'), findsNothing);
      });
    }
  });

  group('local state', () {
    // updateSegment goes through the global api: accept its PUT.
    late ApiClient saved;
    setUp(() {
      saved = api;
      api = ApiClient(
          httpClient: MockClient((_) async => http.Response('{}', 200)));
    });
    tearDown(() => api = saved);

    testWidgets('moving an endpoint removes hint and notice', (tester) async {
      final ok = _notifier(_segment(prefer: [2], lost: true));
      await _pump(tester, ok);
      expect(_noticeTwo, findsOneWidget);
      await ok.updateSegment('seg-1',
          segmentType: 'train',
          label: 'x',
          startLat: 48.0,
          startLon: 2.0,
          endLat: 48.58,
          endLon: 7.73,
          date: '2026-01-01',
          routeMode: 'rail');
      await tester.pump();
      expect(_noticeTwo, findsNothing);
      expect(find.textContaining('other line'), findsNothing);
      final seg = ok.itemsFacet.items.single['segment'] as Map;
      expect(seg['route_line_prefer'], isEmpty);
      expect(seg['route_lines'], isEmpty);
    });

    testWidgets('turning rail off clears lines but keeps the choice',
        (tester) async {
      final ok = _notifier(_segment(prefer: [2]));
      await _pump(tester, ok);
      expect(find.text(_hint), findsOneWidget);
      await ok.updateSegment('seg-1',
          segmentType: 'train',
          label: 'x',
          startLat: 48.88,
          startLon: 2.36,
          endLat: 48.58,
          endLon: 7.73,
          date: '2026-01-01',
          routeMode: 'great_circle');
      await tester.pump();
      expect(find.textContaining('other line'), findsNothing);
      final seg = ok.itemsFacet.items.single['segment'] as Map;
      expect(seg['route_line_prefer'], [2]);
      expect(seg['route_lines'], isEmpty);
    });

    testWidgets('a finished resolve updates hint, notice and choice',
        (tester) async {
      final n = _notifier(_segment());
      await _pump(tester, n);
      expect(find.text(_hint), findsOneWidget);

      n.applyResolvedSegment('seg-1', {
        ..._segment(drawn: 'r2', prefer: [2], lost: false),
      });
      n.notifyListeners(); // the poller does this after applying a resolve
      await tester.pump();
      expect(find.text('via Nancy · 500 km · 1 other line ›'), findsOneWidget);
      final seg = n.itemsFacet.items.single['segment'] as Map;
      expect(seg['route_line_prefer'], [2]);

      n.applyResolvedSegment('seg-1', {
        ..._segment(drawn: 'r1', prefer: [2], lost: true),
      });
      n.notifyListeners();
      await tester.pump();
      expect(_noticeTwo, findsOneWidget);
    });

    testWidgets('after a resolve the chooser selects the new choice',
        (tester) async {
      final n = _notifier(_segment());
      await _pump(tester, n);
      n.applyResolvedSegment('seg-1', _segment(drawn: 'r2', prefer: [2]));
      n.notifyListeners();
      await tester.pump();
      await tester.tap(find.textContaining('other line'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 400));
      expect(
          tester
              .widget<RadioGroup<String>>(find.byType(RadioGroup<String>))
              .groupValue,
          'r2');
    });

    test('a 202 marks the segment pending and remembers the choice', () async {
      final service = _Service();
      final n = _notifier(_segment(), service);
      final done = n.setRouteLine('seg-1', key: 'r2');
      await Future<void>.delayed(Duration.zero); // the PUT answers
      final seg = n.itemsFacet.items.single['segment'] as Map;
      expect(seg['route_status'], 'pending');
      expect(seg['route_line_prefer'], [2]);
      expect(seg['route_line'], 'r2');
      expect(service.calls, [('seg-1', 'r2', false)]);
      n.stopSegmentResolvePolling();
      await done;
    });

    testWidgets('a resolve from an older server leaves the fields alone',
        (tester) async {
      final n = _notifier(_segment());
      await _pump(tester, n);
      n.applyResolvedSegment('seg-1', {
        'route_mode': 'rail',
        'route_polyline': jsonEncode([[2.36, 48.88], [7.73, 48.58]]),
      });
      await tester.pump();
      expect(find.text(_hint), findsOneWidget);
    });
  });
}
