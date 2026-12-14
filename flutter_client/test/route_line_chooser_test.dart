// The rail-line chooser (issue #780, unit U4): list, selection, Save, and
// bottom sheet versus dialog by width.

import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/projects/route_line_chooser.dart';
import 'package:traxjourney_client/src/projects/segment_dialog.dart';

Map<String, dynamic> _line(String key, String label, double km,
        {bool shortest = false}) =>
    {
      'key': key,
      'label': label,
      'length_km': km,
      'relation_ids': [int.parse(key.substring(1)), int.parse(key.substring(1)) + 100],
      'shortest': shortest,
      'preview': '_p~iF~ps|U_ulLnnqC',
    };

Map<String, dynamic> _seg({List<int> prefer = const [], bool edited = false}) => {
      'id': 'seg-1',
      'segment_type': 'train',
      'route_mode': 'rail',
      'route_status': 'resolved',
      'route_edited': edited,
      'route_line': 'r1',
      'route_line_prefer': prefer,
      'route_lines': [
        _line('r1', 'via Champagne-Ardenne TGV', 438, shortest: true),
        _line('r2', 'via Nancy', 500.4),
      ],
    };

class _Service extends ProjectService {
  final List<(String?, bool)> calls = [];
  @override
  Future<Map<String, dynamic>> setRouteLine(ProjectRef ref, String segId,
      {String? key, bool force = false}) async {
    calls.add((key, force));
    return {'route_status': 'resolved'};
  }
}

late _Service _service;
late ProjectNotifier _notifier;

Future<void> _open(WidgetTester tester, Map<String, dynamic> seg,
    {double width = 1200, bool force = false}) async {
  tester.view.physicalSize = Size(width, 900);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  _service = _Service();
  _notifier = ProjectNotifier(_service)
    ..ref = const ProjectRef(id: 'trip', name: 'trip', role: 'owner');
  _notifier.itemsFacetWriter.setItems([
    {'item_type': 'segment', 'segment': seg},
  ]);
  await tester.pumpWidget(MaterialApp(
    home: Scaffold(
      body: Builder(
        builder: (context) => TextButton(
          onPressed: () =>
              showRouteLineChooser(context, _notifier, seg, force: force),
          child: const Text('open'),
        ),
      ),
    ),
  ));
  await tester.tap(find.text('open'));
  await tester.pump();
  await tester.pump(const Duration(milliseconds: 400));
}

Finder get _save => find.widgetWithText(FilledButton, 'Save');

bool _saveEnabled(WidgetTester t) => t.widget<FilledButton>(_save).onPressed != null;

void main() {
  _dialogTests();
  testWidgets('lists Automatic and every line with label and length',
      (tester) async {
    await _open(tester, _seg());
    expect(find.text('Automatic'), findsOneWidget);
    expect(find.text('Picks the line that best fits the stations'),
        findsOneWidget);
    expect(find.text('via Champagne-Ardenne TGV'), findsOneWidget);
    expect(find.text('via Nancy'), findsOneWidget);
    expect(find.textContaining('438 km'), findsOneWidget);
    expect(find.textContaining('shortest'), findsOneWidget);
    expect(find.textContaining('drawn now'), findsOneWidget);
    expect(find.textContaining('500.4 km'), findsOneWidget);
  });

  testWidgets('nothing chosen: Automatic is selected and Save is disabled',
      (tester) async {
    await _open(tester, _seg());
    expect(tester.widget<RadioGroup<String>>(find.byType(RadioGroup<String>)).groupValue, '');
    expect(_saveEnabled(tester), isFalse);
  });

  testWidgets('a chosen line is the selection, not Automatic', (tester) async {
    await _open(tester, _seg(prefer: [102, 2]));
    expect(tester.widget<RadioGroup<String>>(find.byType(RadioGroup<String>)).groupValue, 'r2');
    expect(_saveEnabled(tester), isFalse);
  });

  testWidgets('picking another line enables Save, which sends its key',
      (tester) async {
    await _open(tester, _seg());
    await tester.tap(find.text('via Nancy'));
    await tester.pump();
    expect(_saveEnabled(tester), isTrue);
    await tester.tap(_save);
    await tester.pump();
    await tester.pump();
    expect(_service.calls, [('r2', false)]);
    // The 202 flips the segment to pending locally and remembers the choice.
  });

  testWidgets('saving Automatic sends null', (tester) async {
    await _open(tester, _seg(prefer: [2]));
    await tester.tap(find.text('Automatic'));
    await tester.pump();
    expect(_saveEnabled(tester), isTrue);
    await tester.tap(_save);
    await tester.pump();
    await tester.pump();
    expect(_service.calls, [(null, false)]);
  });

  testWidgets('force is passed on for an edited segment', (tester) async {
    await _open(tester, _seg(edited: true), force: true);
    await tester.tap(find.text('via Nancy'));
    await tester.pump();
    await tester.tap(_save);
    await tester.pump();
    await tester.pump();
    expect(_service.calls, [('r2', true)]);
  });

  testWidgets('Cancel calls nothing', (tester) async {
    await _open(tester, _seg());
    await tester.tap(find.text('via Nancy'));
    await tester.pump();
    await tester.tap(find.text('Cancel'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    expect(_service.calls, isEmpty);
    expect(find.text('Automatic'), findsNothing);
  });

  testWidgets('a 400 px screen gets a bottom sheet', (tester) async {
    await _open(tester, _seg(), width: 400);
    expect(find.byType(BottomSheet), findsOneWidget);
    expect(find.byType(Dialog), findsNothing);
  });

  testWidgets('a 1200 px screen gets a dialog', (tester) async {
    await _open(tester, _seg(), width: 1200);
    expect(find.byType(Dialog), findsOneWidget);
    expect(find.byType(BottomSheet), findsNothing);
  });
}

void _dialogTests() {
  Future<void> pumpDialog(WidgetTester tester, Map<String, dynamic> seg) async {
    tester.view.physicalSize = const Size(1200, 1600);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final n = ProjectNotifier(_Service())
      ..ref = const ProjectRef(id: 'trip', name: 'trip', role: 'owner');
    n.itemsFacetWriter.setItems([
      {'item_type': 'segment', 'segment': seg},
    ]);
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: SegmentDialog(notifier: n, editSegment: seg),
        ),
      ),
    ));
    await tester.pump();
  }

  testWidgets('the segment dialog shows a Line row with the current choice',
      (tester) async {
    await pumpDialog(tester, _seg(prefer: [2]));
    expect(find.byKey(const ValueKey('segment_line_row')), findsOneWidget);
    expect(find.text('via Nancy'), findsOneWidget);
  });

  testWidgets('the segment dialog has no Line row without lines',
      (tester) async {
    await pumpDialog(tester, {..._seg(), 'route_lines': <Map>[]});
    expect(find.byKey(const ValueKey('segment_line_row')), findsNothing);
  });
}
