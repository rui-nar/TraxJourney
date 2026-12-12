/// A save refused on a plan limit keeps its dialog and opens the sheet (#716).
///
/// For every dialog that saves trip data — memory, journal entry, segment,
/// person, encounter — a `quota_exceeded` 402 leaves the dialog open with what
/// the user typed, shows no error banner, and opens the upgrade sheet exactly
/// once; a refusal measured on another account opens the owner dialog
/// instead; any other failure still shows its banner and opens no sheet.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:cross_file/cross_file.dart';
import 'package:file_picker/file_picker.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/billing/plan_picker.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/encounter_dialog.dart';
import 'package:traxjourney_client/src/projects/journal_dialog.dart';
import 'package:traxjourney_client/src/projects/memory_dialog.dart';
import 'package:traxjourney_client/src/projects/person_form_dialog.dart';
import 'package:traxjourney_client/src/projects/project_data_cache.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/projects/segment_dialog.dart';

const _ref = ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');

const _detail = 'This would make the trip longer than your plan allows.';

String _refusal({int? accountId}) => jsonEncode({
      'detail': _detail,
      'code': 'quota_exceeded',
      'resource': 'trip_days',
      'plan': 'free',
      'limit': 30,
      'used': 30,
      'needed': 31,
      'account_id': ?accountId,
    });

/// The owner dialog's title (owner_limit_dialog.dart).
const _ownerTitle = 'Trip owner’s limit';

/// Answers [write] (a method and path) with [status]/[body]; the billing
/// catalogue and anything else with 404, so the sheet opens on "Plans are
/// unavailable" without needing a store.
void _answer(String write, int status, String body) {
  api = ApiClient(
      baseUrl: '',
      httpClient: MockClient((req) async {
        if ('${req.method} ${req.url.path}' == write) {
          return http.Response(body, status);
        }
        return http.Response('{}', 404);
      }));
}

/// Like [_answer], but [write] is answered only when the returned completer
/// is completed: the save stays in flight until the test says so.
Completer<http.Response> _answerLater(String write) {
  final answer = Completer<http.Response>();
  api = ApiClient(
      baseUrl: '',
      httpClient: MockClient((req) async {
        if ('${req.method} ${req.url.path}' == write) return answer.future;
        return http.Response('{}', 404);
      }));
  return answer;
}

/// #731: [dialog] is dismissed while its save is in flight, then the server
/// refuses the save on a plan limit. The sheet opens once, on the screen
/// underneath, and nothing is left on [n] to open it again later.
Future<void> _dismissThenRefuse(
  WidgetTester tester, {
  required Type dialog,
  required Completer<http.Response> answer,
  required ProjectNotifier n,
}) async {
  await tester.pump();
  Navigator.of(tester.element(find.byType(dialog))).pop();
  await _settle(tester);
  expect(find.byType(dialog), findsNothing);
  expect(find.byType(PlanPicker), findsNothing);

  answer.complete(http.Response(_refusal(), 402));
  await _settle(tester);

  expect(find.byType(PlanPicker), findsOneWidget);
  expect(n.quotaError, isNull);
  await _closeSheet(tester);
  expect(find.byType(PlanPicker), findsNothing);
  expect(n.quotaError, isNull);
}

/// Opens [dialog] through a real showDialog(), like the app does.
Future<void> _open(WidgetTester tester, Widget dialog) async {
  tester.view.physicalSize = const Size(900, 1400);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  await tester.pumpWidget(MaterialApp(
    home: Scaffold(
      body: Builder(
        builder: (context) => ElevatedButton(
          onPressed: () => showDialog<void>(
            context: context,
            builder: (_) => dialog,
          ),
          child: const Text('open'),
        ),
      ),
    ),
  ));
  await tester.tap(find.text('open'));
  await _settle(tester);
}

/// Bounded: while the sheet is open the dialog's Save shows a spinner, so
/// pumpAndSettle would never return.
Future<void> _settle(WidgetTester tester) async {
  for (var i = 0; i < 12; i++) {
    await tester.pump(const Duration(milliseconds: 50));
  }
}

Finder _field(String text) => find.byWidgetPredicate(
    (w) => w is TextField && w.controller?.text == text);

/// Closes the open sheet, the way a user swiping it down would.
Future<void> _closeSheet(WidgetTester tester) async {
  Navigator.of(tester.element(find.byType(PlanPicker))).pop();
  await _settle(tester);
}

/// The refused dialog: still open, its input intact, no banner, one sheet —
/// and once the sheet is closed, no banner and no second sheet.
Future<void> _expectRefusalHandled(
  WidgetTester tester, {
  required Type dialog,
  required String input,
}) async {
  expect(find.byType(PlanPicker), findsOneWidget);
  expect(find.byType(dialog), findsOneWidget);
  expect(_field(input), findsOneWidget);
  expect(find.textContaining(_detail), findsNothing);
  expect(find.textContaining('Failed to save'), findsNothing);

  await _closeSheet(tester);
  expect(find.byType(PlanPicker), findsNothing);
  expect(find.byType(dialog), findsOneWidget);
  expect(_field(input), findsOneWidget);
  expect(find.textContaining(_detail), findsNothing);
  expect(find.textContaining('Failed to save'), findsNothing);
}

ProjectNotifier _notifier() => ProjectNotifier(ProjectService())..ref = _ref;

/// Fakes the file_picker plugin — mirrors memory_dialog_save_result_test.dart.
class _FakeFilePickerPlatform extends FilePickerPlatform {
  _FakeFilePickerPlatform(this.filesToReturn);
  final List<PlatformFile> Function() filesToReturn;

  @override
  Future<List<PlatformFile>> pickFiles({
    String? dialogTitle,
    String? initialDirectory,
    FileType type = FileType.any,
    List<String>? allowedExtensions,
    Function(FilePickerStatus)? onFileLoading,
    int compressionQuality = 0,
    AndroidOptions androidOptions = const AndroidOptions(),
    DarwinOptions darwinOptions = const DarwinOptions(),
    WindowsOptions windowsOptions = const WindowsOptions(),
    LinuxOptions linuxOptions = const LinuxOptions(),
    WebOptions webOptions = const WebOptions(),
  }) async =>
      filesToReturn();

  @override
  Future<PlatformFile?> pickFile({
    String? dialogTitle,
    String? initialDirectory,
    FileType type = FileType.any,
    List<String>? allowedExtensions,
    Function(FilePickerStatus)? onFileLoading,
    int compressionQuality = 0,
    AndroidOptions androidOptions = const AndroidOptions(),
    DarwinOptions darwinOptions = const DarwinOptions(),
    WindowsOptions windowsOptions = const WindowsOptions(),
    LinuxOptions linuxOptions = const LinuxOptions(),
    WebOptions webOptions = const WebOptions(),
  }) async {
    final files = filesToReturn();
    return files.isEmpty ? null : files.first;
  }
}

final class _FakePlatformFile extends PlatformFile {
  _FakePlatformFile({required this.name, required this.bytes});

  @override
  final String name;

  final Uint8List bytes;

  @override
  Uri get uri => Uri.dataFromBytes(bytes);

  @override
  XFile get xFile => XFile.fromData(bytes, name: name);

  @override
  Future<int?> length() async => bytes.length;

  @override
  int? lengthSync() => bytes.length;

  @override
  Future<Uint8List> readAsBytes() async => bytes;

  @override
  Stream<Uint8List> readAsByteStream() => Stream.value(bytes);
}

// A real 1x1 PNG: Image.memory needs decodable bytes.
final Uint8List _tinyPng = base64Decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=');

void main() {
  final savedApi = api;
  setUp(() => projectDataCache.resetForTest());
  tearDown(() => api = savedApi);

  group('memory', () {
    Future<void> typeTitle(WidgetTester tester) => tester.enterText(
        find.widgetWithText(TextField, 'Title (optional)'), 'Sunrise');

    testWidgets('a refused create keeps the dialog and opens one sheet',
        (tester) async {
      _answer('POST /api/memories/', 402, _refusal());
      final n = _notifier();
      await _open(tester, MemoryDialog(notifier: n, initialDate: '2026-01-01'));
      await typeTitle(tester);

      await tester.tap(find.text('Save'));
      await _settle(tester);

      await _expectRefusalHandled(tester,
          dialog: MemoryDialog, input: 'Sunrise');
      expect(n.itemsFacet.items, isEmpty);
    });

    testWidgets('dismissed while saving, then refused: one sheet, nothing left',
        (tester) async {
      final answer = _answerLater('POST /api/memories/');
      final n = _notifier();
      await _open(tester, MemoryDialog(notifier: n, initialDate: '2026-01-01'));
      await typeTitle(tester);

      await tester.tap(find.text('Save'));
      await _dismissThenRefuse(tester,
          dialog: MemoryDialog, answer: answer, n: n);
    });

    testWidgets('a refused update (trip length) keeps the dialog too',
        (tester) async {
      _answer('PUT /api/memories/m1', 402, _refusal());
      final n = _notifier();
      await _open(
          tester,
          MemoryDialog(notifier: n, editMemory: const {
            'id': 'm1',
            'date': '2026-01-01',
            'name': 'Sunrise',
            'photos': <String>[],
          }));

      await tester.tap(find.text('Save'));
      await _settle(tester);

      await _expectRefusalHandled(tester,
          dialog: MemoryDialog, input: 'Sunrise');
    });

    testWidgets('any other failure shows the banner and no sheet',
        (tester) async {
      _answer('POST /api/memories/', 500, '{"detail":"Server exploded"}');
      await _open(tester,
          MemoryDialog(notifier: _notifier(), initialDate: '2026-01-01'));

      await tester.tap(find.text('Save'));
      await _settle(tester);

      expect(find.byType(MemoryDialog), findsOneWidget);
      expect(find.text('Server exploded'), findsOneWidget);
      expect(find.byType(PlanPicker), findsNothing);
    });

    testWidgets('a refusal on the owner\'s account opens the owner dialog',
        (tester) async {
      _answer('POST /api/memories/', 402, _refusal(accountId: 99));
      await _open(tester,
          MemoryDialog(notifier: _notifier(), initialDate: '2026-01-01'));
      await typeTitle(tester);

      await tester.tap(find.text('Save'));
      await _settle(tester);

      expect(find.text(_ownerTitle), findsOneWidget);
      expect(find.text('Their plan covers trips of up to 30 days.'),
          findsOneWidget);
      expect(find.byType(PlanPicker), findsNothing);
      expect(find.textContaining(_detail), findsNothing);
      expect(find.byType(MemoryDialog), findsOneWidget);
      expect(_field('Sunrise'), findsOneWidget);
    });

    testWidgets('three refused photo uploads in one save open one sheet',
        (tester) async {
      FilePickerPlatform.instance = _FakeFilePickerPlatform(() => [
            for (var i = 0; i < 3; i++)
              _FakePlatformFile(name: 'p$i.png', bytes: _tinyPng),
          ]);
      var uploads = 0;
      api = ApiClient(
          baseUrl: '',
          httpClient: MockClient((req) async {
            final at = '${req.method} ${req.url.path}';
            if (at == 'POST /api/memories/') return http.Response('{}', 200);
            if (at == 'GET /api/projects/Trip/meta') {
              return http.Response(
                  jsonEncode({
                    'name': 'Trip',
                    'items': [
                      {
                        'item_type': 'memory',
                        'memory': {
                          'id': 'mem-real-1',
                          'date': '2026-01-01',
                          'photos': <String>[],
                        },
                      },
                    ],
                  }),
                  200);
            }
            if (at == 'POST /api/memories/mem-real-1/photos') {
              uploads++;
              return http.Response(_refusal(), 402);
            }
            return http.Response('{}', 404);
          }))
        ..setToken('tok');
      await _open(tester,
          MemoryDialog(notifier: _notifier(), initialDate: '2026-01-01'));
      await tester.tap(find.text('Add photos'));
      await _settle(tester);

      await tester.tap(find.text('Save'));
      await _settle(tester);

      expect(uploads, 3);
      // The memory itself saved, so the dialog closed; the photos' refusal
      // opens one sheet, not three.
      expect(find.byType(MemoryDialog), findsNothing);
      expect(find.byType(PlanPicker), findsOneWidget);
      await _closeSheet(tester);
      expect(find.byType(PlanPicker), findsNothing);
    });
  });

  group('journal entry', () {
    Future<void> typeNotes(WidgetTester tester) => tester.enterText(
        find.widgetWithText(TextField, 'Notes'), 'A long day');

    testWidgets('a refused create keeps the dialog and opens one sheet',
        (tester) async {
      _answer('POST /api/journal/', 402, _refusal());
      final n = _notifier();
      await _open(
          tester, JournalDialog(notifier: n, initialDate: '2026-01-01'));
      await typeNotes(tester);

      await tester.tap(find.text('Save'));
      await _settle(tester);

      await _expectRefusalHandled(tester,
          dialog: JournalDialog, input: 'A long day');
      expect(n.itemsFacet.items, isEmpty);
    });

    testWidgets('dismissed while saving, then refused: one sheet, nothing left',
        (tester) async {
      final answer = _answerLater('POST /api/journal/');
      final n = _notifier();
      await _open(
          tester, JournalDialog(notifier: n, initialDate: '2026-01-01'));
      await typeNotes(tester);

      await tester.tap(find.text('Save'));
      await _dismissThenRefuse(tester,
          dialog: JournalDialog, answer: answer, n: n);
    });

    testWidgets('a refused update (trip length) keeps the dialog too',
        (tester) async {
      _answer('PUT /api/journal/j1', 402, _refusal());
      await _open(
          tester,
          JournalDialog(notifier: _notifier(), editEntry: const {
            'id': 'j1',
            'date': '2026-01-01',
            'description': 'A long day',
            'photos': <String>[],
          }));

      await tester.tap(find.text('Save'));
      await _settle(tester);

      await _expectRefusalHandled(tester,
          dialog: JournalDialog, input: 'A long day');
    });

    testWidgets('any other failure shows the banner and no sheet',
        (tester) async {
      _answer('POST /api/journal/', 500, '{"detail":"Server exploded"}');
      await _open(tester,
          JournalDialog(notifier: _notifier(), initialDate: '2026-01-01'));

      await tester.tap(find.text('Save'));
      await _settle(tester);

      expect(find.byType(JournalDialog), findsOneWidget);
      expect(find.text('Server exploded'), findsOneWidget);
      expect(find.byType(PlanPicker), findsNothing);
    });
  });

  group('segment', () {
    // Two activities, so a create preselected on the first gets its date and
    // both ends from them.
    ProjectNotifier withActivities() => _notifier()
      ..itemsFacetWriter.setActivities([
        {
          'id': 1,
          'name': 'Ride 1',
          'start_date_local': '2026-01-01T08:00:00',
          'start_latlng': [47.0, 1.0],
          'end_latlng': [48.8, 2.3],
        },
        {
          'id': 2,
          'name': 'Ride 2',
          'start_date_local': '2026-01-02T08:00:00',
          'start_latlng': [45.7, 4.8],
          'end_latlng': [45.0, 5.0],
        },
      ]);

    Future<void> openCreate(WidgetTester tester, ProjectNotifier n) async {
      await _open(tester,
          SegmentDialog(notifier: n, preselectedStartActivityId: 1));
      await tester.enterText(
          find.widgetWithText(TextField, 'Label (optional)'), 'Paris - Lyon');
    }

    testWidgets('a refused create keeps the dialog and opens one sheet',
        (tester) async {
      _answer('POST /api/projects/Trip/segments', 402, _refusal());
      final n = withActivities();
      await openCreate(tester, n);

      await tester.tap(find.text('Save'));
      await _settle(tester);

      await _expectRefusalHandled(tester,
          dialog: SegmentDialog, input: 'Paris - Lyon');
      expect(n.itemsFacet.items, isEmpty);
      // Save is usable again.
      expect(find.text('Save'), findsOneWidget);
    });

    testWidgets('dismissed while saving, then refused: one sheet, nothing left',
        (tester) async {
      final answer = _answerLater('POST /api/projects/Trip/segments');
      final n = withActivities();
      await openCreate(tester, n);

      await tester.tap(find.text('Save'));
      await _dismissThenRefuse(tester,
          dialog: SegmentDialog, answer: answer, n: n);
    });

    testWidgets('a refused update keeps the dialog and opens one sheet',
        (tester) async {
      _answer('PUT /api/projects/Trip/segments/s1', 402, _refusal());
      await _open(
          tester,
          SegmentDialog(notifier: _notifier(), editSegment: const {
            'id': 's1',
            'segment_type': 'flight',
            'label': 'Paris - Lyon',
            'date': '2026-01-01',
            'start': {'lat': 48.8, 'lon': 2.3},
            'end': {'lat': 45.7, 'lon': 4.8},
          }));

      await tester.tap(find.text('Save'));
      await _settle(tester);

      await _expectRefusalHandled(tester,
          dialog: SegmentDialog, input: 'Paris - Lyon');
    });

    testWidgets('any other failure closes the dialog as before, no sheet',
        (tester) async {
      _answer('POST /api/projects/Trip/segments', 500,
          '{"detail":"Server exploded"}');
      final n = withActivities();
      await openCreate(tester, n);

      await tester.tap(find.text('Save'));
      await _settle(tester);

      expect(find.byType(SegmentDialog), findsNothing);
      expect(find.byType(PlanPicker), findsNothing);
      expect(n.error, 'Server exploded');
    });
  });

  group('dismissed while saving, then refused (#731)', () {
    testWidgets('person: one sheet, nothing left', (tester) async {
      final answer = _answerLater('POST /api/people/');
      final n = _notifier();
      await _open(tester, PersonFormDialog(notifier: n));
      await tester.enterText(
          find.widgetWithText(TextFormField, 'Name'), 'Alice');

      await tester.tap(find.widgetWithText(FilledButton, 'Add'));
      await _dismissThenRefuse(tester,
          dialog: PersonFormDialog, answer: answer, n: n);
    });

    testWidgets('encounter: one sheet, nothing left', (tester) async {
      final answer = _answerLater('POST /api/encounters/');
      final n = _notifier()
        ..itemsFacetWriter.setPeople([
          {'id': 1, 'name': 'Alice'},
        ]);
      await _open(
          tester,
          EncounterDialog(
              notifier: n, initialDate: '2026-01-01', initialPersonId: 1));

      await tester.tap(find.widgetWithText(ElevatedButton, 'Save'));
      await _dismissThenRefuse(tester,
          dialog: EncounterDialog, answer: answer, n: n);
    });

    testWidgets('any other failure after a dismissal opens no sheet',
        (tester) async {
      final answer = _answerLater('POST /api/people/');
      final n = _notifier();
      await _open(tester, PersonFormDialog(notifier: n));
      await tester.enterText(
          find.widgetWithText(TextFormField, 'Name'), 'Alice');
      await tester.tap(find.widgetWithText(FilledButton, 'Add'));
      await tester.pump();
      Navigator.of(tester.element(find.byType(PersonFormDialog))).pop();
      await _settle(tester);

      answer.complete(http.Response('boom', 500));
      await _settle(tester);

      expect(find.byType(PlanPicker), findsNothing);
      expect(n.quotaError, isNull);
    });
  });

  group('person', () {
    Future<void> openAndType(WidgetTester tester) async {
      await _open(tester, PersonFormDialog(notifier: _notifier()));
      await tester.enterText(
          find.widgetWithText(TextFormField, 'Name'), 'Alice');
      await tester.tap(find.widgetWithText(FilledButton, 'Add'));
      await _settle(tester);
    }

    testWidgets('a refused create keeps the dialog and opens one sheet',
        (tester) async {
      _answer('POST /api/people/', 402, _refusal());
      await openAndType(tester);

      await _expectRefusalHandled(tester,
          dialog: PersonFormDialog, input: 'Alice');
    });

    testWidgets('any other failure shows the banner and no sheet',
        (tester) async {
      _answer('POST /api/people/', 500, '{"detail":"Server exploded"}');
      await openAndType(tester);

      expect(find.byType(PersonFormDialog), findsOneWidget);
      expect(find.text('Server exploded'), findsOneWidget);
      expect(find.byType(PlanPicker), findsNothing);
    });

    testWidgets('a refusal on the owner\'s account opens the owner dialog',
        (tester) async {
      _answer('POST /api/people/', 402, _refusal(accountId: 99));
      await openAndType(tester);

      expect(find.text(_ownerTitle), findsOneWidget);
      expect(find.byType(PlanPicker), findsNothing);
      expect(find.textContaining(_detail), findsNothing);
      expect(find.byType(PersonFormDialog), findsOneWidget);
    });
  });

  group('encounter', () {
    Future<void> openAndType(WidgetTester tester) async {
      final n = _notifier()
        ..itemsFacetWriter.setPeople([
          {'id': 1, 'name': 'Alice'},
        ]);
      await _open(
          tester,
          EncounterDialog(
              notifier: n, initialDate: '2026-01-01', initialPersonId: 1));
      await tester.enterText(
          find.widgetWithText(TextField, 'Note'), 'Met at the station');
      await tester.tap(find.widgetWithText(ElevatedButton, 'Save'));
      await _settle(tester);
    }

    testWidgets('a refused create keeps the dialog and opens one sheet',
        (tester) async {
      _answer('POST /api/encounters/', 402, _refusal());
      await openAndType(tester);

      await _expectRefusalHandled(tester,
          dialog: EncounterDialog, input: 'Met at the station');
    });

    testWidgets('any other failure shows the banner and no sheet',
        (tester) async {
      _answer('POST /api/encounters/', 500, '{"detail":"Server exploded"}');
      await openAndType(tester);

      expect(find.byType(EncounterDialog), findsOneWidget);
      expect(find.text('Server exploded'), findsOneWidget);
      expect(find.byType(PlanPicker), findsNothing);
    });
  });
}
