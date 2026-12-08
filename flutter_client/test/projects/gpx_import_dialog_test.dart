/// Tests for GpxImportDialog — the pick → review → confirm flow (issue #260).
///
/// The dialog's whole reason for existing is that the user should confirm what
/// the file says rather than transcribe it, and should never meet a rejection
/// after filling in a form. So there is a test per state the flow can be in:
/// reading, a choice between tracks, a prefilled review, a route with no clock,
/// a duplicate, a date outside the trip, a rejection, and a success.
library;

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
import 'package:traxjourney_client/src/projects/gpx_import_dialog.dart';

const _ref = ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');

final Uint8List _gpxBytes = utf8.encode('<gpx></gpx>');

/// A short encoded polyline, so the preview has something to draw.
const _outline = 'ab~bGgcoeA??';

Map<String, dynamic> _candidate({
  int index = 0,
  String? name = 'Morning ride',
  String? type = 'ride',
  bool isRoute = false,
  bool hasTimes = true,
  String? startedAt = '2024-08-12T07:33:12Z',
  String? endedAt = '2024-08-12T10:37:00Z',
  int? movingSeconds = 9810,
  double? gain = 610,
  List<String> errors = const [],
  List<String> warnings = const [],
  String? timezone,
  String? startLocal,
  String? endLocal,
  String? typeExact,
  bool? isConnection,
}) =>
    {
      'index': index,
      'name': name,
      'activity_type': type,
      'point_count': 12480,
      'distance_m': 42300.0,
      'is_route': isRoute,
      'has_times': hasTimes,
      'started_at': startedAt,
      'ended_at': endedAt,
      'elapsed_seconds': 11028,
      'moving_seconds': movingSeconds,
      'elevation_gain_m': gain,
      'elevation_gain_estimated': true,
      'polyline': errors.isEmpty ? _outline : null,
      'errors': errors,
      'warnings': warnings,
      'timezone': ?timezone,
      'start_local': ?startLocal,
      'end_local': ?endLocal,
      'activity_type_exact': ?typeExact,
      'is_connection': ?isConnection,
    };

String _inspectBody({
  List<Map<String, dynamic>>? candidates,
  String? suggestedName = 'Morning ride',
  Map<String, dynamic>? duplicateOf,
  List<String> errors = const [],
}) =>
    jsonEncode({
      'candidates': candidates ?? [_candidate()],
      'suggested_name': suggestedName,
      'duplicate_of': duplicateOf,
      'errors': errors,
    });

/// Fakes the file_picker plugin so tests can pick a .gpx file without a real
/// platform channel — mirrors memory_dialog_save_result_test.dart's fake.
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

/// file_picker 12 made [PlatformFile] abstract and moved the bytes behind
/// readAsBytes(), so tests supply their own in-memory file rather than
/// constructing one from a byte list.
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

/// Records what the dialog sent, so a test can assert on the request as well as
/// on the pixels.
class _Recorder {
  final List<http.BaseRequest> requests = [];
  final List<String> bodies = [];
  GpxImportResult? result;

  http.Client client({
    String inspect = '',
    int inspectStatus = 200,
    String import = '{"activity_id": -42, "total": 3}',
    int importStatus = 200,
    String importAll = '{"imported": [], "skipped": []}',
  }) =>
      MockClient((request) async {
        requests.add(request);
        // MockClient hands the handler a materialised Request, not the
        // MultipartRequest that was sent, so the fields have to be read
        // back out of the encoded body.
        bodies.add(request.body);
        final isInspect = request.url.path.endsWith('/gpx/inspect');
        final isAll = request.url.path.endsWith('/import-gpx-tracks');
        return http.Response(
          isInspect
              ? (inspect.isEmpty ? _inspectBody() : inspect)
              : isAll ? importAll : import,
          isInspect ? inspectStatus : importStatus,
        );
      });

  /// One field's value, pulled out of the last multipart body.
  String? field(String name) =>
      RegExp('name="$name"' r'\r?\n\r?\n([^\r\n]*)')
          .firstMatch(bodies.last)
          ?.group(1);

  bool sent(String name) => bodies.last.contains('name="$name"');
}

Widget _harness(
  _Recorder recorder, {
  http.Client? client,
  String? tripStart,
  String? tripEnd,
  ({String name, Uint8List bytes})? initialFile,
  void Function()? onSessionEnded,
}) {
  // The dialog sends through the global [api]; the tests' MockClient sits in it.
  api = ApiClient(httpClient: client ?? recorder.client())
    ..setToken('tok')
    ..onSessionEnded = onSessionEnded;
  return MaterialApp(
      home: Scaffold(
        body: Builder(
          builder: (context) => ElevatedButton(
            onPressed: () async {
              recorder.result = await showDialog<GpxImportResult>(
                context: context,
                builder: (_) => GpxImportDialog(
                  projectRef: _ref,
                  tripStart: tripStart,
                  tripEnd: tripEnd,
                  initialFile: initialFile,
                ),
              );
            },
            child: const Text('open'),
          ),
        ),
      ),
    );
}

Future<void> _openAndPick(WidgetTester tester) async {
  FilePickerPlatform.instance = _FakeFilePickerPlatform(
    () => [_FakePlatformFile(name: '2024-08-12_073312.gpx', bytes: _gpxBytes)],
  );
  await tester.tap(find.text('open'));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const ValueKey('gpx_pick_file')));
  await tester.pumpAndSettle();
}

ElevatedButton _confirmButton(WidgetTester tester) => tester
    .widget<ElevatedButton>(find.byKey(const ValueKey('gpx_import_confirm')));

void main() {
  final savedApi = api;
  tearDown(() => api = savedApi);

  testWidgets('the file is read as soon as it is picked', (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(recorder));
    await _openAndPick(tester);

    expect(recorder.requests.first.url.path,
        endsWith('/api/projects/Trip/activities/gpx/inspect'));
    expect(find.text('Import this track?'), findsOneWidget);
  });

  testWidgets('every field arrives filled in from the file', (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(recorder));
    await _openAndPick(tester);

    // The name comes from the track, not from the device's filename — which is
    // the whole point of reading the file before asking anything.
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('gpx_name_field')))
            .controller!
            .text,
        'Morning ride');
    expect(find.byKey(const ValueKey('gpx_from_file_note')), findsOneWidget);
    expect(find.text('Required'), findsNothing);
    expect(find.byKey(const ValueKey('gpx_climb_estimated')), findsOneWidget);
    expect(find.textContaining('42.3 km'), findsOneWidget);
    expect(find.textContaining('610 m'), findsOneWidget);
  });

  testWidgets('untouched times are not echoed back to the server',
      (tester) async {
    // The form carries only HH:MM and the file's start has seconds in it, so
    // sending the truncated value back changes the fingerprint the server
    // dedupes on — and a re-import of the same file would not be recognised.
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(recorder));
    await _openAndPick(tester);

    await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
    await tester.pumpAndSettle();

    expect(recorder.sent('date'), isFalse);
    expect(recorder.sent('start_time'), isFalse);
    expect(recorder.field('activity_name'), 'Morning ride');
    expect(recorder.field('activity_type'), 'ride');
    expect(recorder.field('track_index'), '0');
  });

  testWidgets('a planned route asks for the date it has not got',
      (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: recorder.client(
          inspect: _inspectBody(candidates: [
        _candidate(
            name: 'Planned loop',
            type: null,
            isRoute: true,
            hasTimes: false,
            startedAt: null,
            endedAt: null,
            movingSeconds: null),
      ])),
    ));
    await _openAndPick(tester);

    expect(find.byKey(const ValueKey('gpx_route_notice')), findsOneWidget);
    expect(find.text('Required'), findsNWidgets(3)); // date, start, end
    expect(_confirmButton(tester).onPressed, isNull,
        reason: 'nothing to submit until the missing facts are supplied');
  });

  testWidgets('a file with several tracks asks which one', (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: recorder.client(
          inspect: _inspectBody(candidates: [
        _candidate(index: 0, name: 'Lap 1'),
        _candidate(index: 1, name: 'Lap 2'),
      ])),
    ));
    await _openAndPick(tester);

    expect(find.text('Which track?'), findsOneWidget);
    expect(find.text('Lap 1'), findsOneWidget);
    expect(find.text('Lap 2'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('gpx_candidate_1')));
    await tester.pumpAndSettle();

    expect(find.text('Import this track?'), findsOneWidget);
  });

  testWidgets('a chosen track is the one submitted', (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: recorder.client(
          inspect: _inspectBody(candidates: [
        _candidate(index: 0, name: 'Lap 1'),
        _candidate(index: 1, name: 'Lap 2'),
      ])),
    ));
    await _openAndPick(tester);
    await tester.tap(find.byKey(const ValueKey('gpx_candidate_1')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
    await tester.pumpAndSettle();

    expect(recorder.field('track_index'), '1');
    expect(recorder.field('activity_name'), 'Lap 2');
  });

  testWidgets('an unusable track is offered but cannot be chosen',
      (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: recorder.client(
          inspect: _inspectBody(candidates: [
        _candidate(index: 0, name: 'Lap 1'),
        _candidate(index: 1, name: 'Lap 2'),
        _candidate(
            index: 2,
            name: 'Empty one',
            errors: const ['Track has fewer than 2 points (1).']),
      ])),
    ));
    await _openAndPick(tester);

    // Shown with its reason rather than hidden: a user who knows the file has
    // three tracks should not be silently offered two.
    expect(find.text('Track has fewer than 2 points (1).'), findsOneWidget);
    await tester.tap(find.byKey(const ValueKey('gpx_candidate_2')));
    await tester.pumpAndSettle();

    expect(find.text('Which track?'), findsOneWidget,
        reason: 'tapping the unusable one must do nothing');
  });

  testWidgets('one usable track among several is not a question worth asking',
      (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: recorder.client(
          inspect: _inspectBody(candidates: [
        _candidate(index: 0, name: 'The real one'),
        _candidate(
            index: 1,
            name: 'Empty one',
            errors: const ['Track has fewer than 2 points (1).']),
      ])),
    ));
    await _openAndPick(tester);

    expect(find.text('Import this track?'), findsOneWidget);
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('gpx_name_field')))
            .controller!
            .text,
        'The real one');
  });

  testWidgets('a track already in the trip is flagged before importing',
      (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: recorder.client(
          inspect: _inspectBody(
              duplicateOf: {'activity_id': -7, 'name': 'Morning ride'})),
    ));
    await _openAndPick(tester);

    expect(find.byKey(const ValueKey('gpx_duplicate_notice')), findsOneWidget);
  });

  testWidgets('a rejected file says why, and stays on the pick step',
      (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: recorder.client(
          inspect: jsonEncode({
            'detail': {
              'errors': [
                'GPX contains only waypoints, and no route or track to import.'
              ]
            }
          }),
          inspectStatus: 422),
    ));
    await _openAndPick(tester);

    expect(find.textContaining('only waypoints'), findsOneWidget);
    expect(find.byKey(const ValueKey('gpx_pick_file')), findsOneWidget);
  });

  testWidgets('a date outside the trip is flagged but not blocked',
      (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(recorder,
        tripStart: '2024-09-01', tripEnd: '2024-09-14'));
    await _openAndPick(tester);

    // The file's own date, 12 August, is before this trip starts.
    expect(
        find.byKey(const ValueKey('gpx_outside_trip_notice')), findsOneWidget);
    expect(_confirmButton(tester).onPressed, isNotNull,
        reason: 'importing a ride from the day before a trip is legitimate');
  });

  testWidgets("a warning is shown in review, and the file's times still go",
      (tester) async {
    // Issue #462: a clock that looks wrong is said, not hidden. The track's
    // own times are still the ones used unless the user edits them: echoing
    // the form's HH:MM would cut a track spanning days down to one.
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: recorder.client(
          inspect: _inspectBody(candidates: [
        _candidate(warnings: [
          "This file's clock looks wrong: 1 timestamp is dated 1970-01-01. "
              'Check the date and times before importing.'
        ]),
      ])),
    ));
    await _openAndPick(tester);

    expect(find.byKey(const ValueKey('gpx_candidate_warning')), findsOneWidget);
    expect(find.textContaining('1970-01-01'), findsOneWidget);
    expect(_confirmButton(tester).onPressed, isNotNull);

    await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
    await tester.pumpAndSettle();

    expect(recorder.sent('date'), isFalse);
    expect(recorder.sent('start_time'), isFalse);
  });

  testWidgets('a date inside the trip is not flagged', (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(recorder,
        tripStart: '2024-08-01', tripEnd: '2024-08-31'));
    await _openAndPick(tester);

    expect(find.byKey(const ValueKey('gpx_outside_trip_notice')), findsNothing);
  });

  testWidgets('a successful import hands back what was created',
      (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(recorder));
    await _openAndPick(tester);
    await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
    await tester.pumpAndSettle();

    expect(recorder.result, isNotNull);
    expect(recorder.result!.activityId, -42);
    expect(recorder.result!.name, 'Morning ride');
  });

  testWidgets('a refused import returns to the review step with the reason',
      (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: recorder.client(
          import: jsonEncode({
            'detail': {
              'errors': [
                'This trip already has "Morning ride" from the same track.'
              ],
              'activity_id': -7
            }
          }),
          importStatus: 409),
    ));
    await _openAndPick(tester);
    await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
    await tester.pumpAndSettle();

    expect(find.textContaining('already has'), findsOneWidget);
    expect(find.text('Import this track?'), findsOneWidget);
  });

  testWidgets('an empty name cannot be submitted', (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(recorder));
    await _openAndPick(tester);

    await tester.enterText(find.byKey(const ValueKey('gpx_name_field')), '   ');
    await tester.pump();

    expect(_confirmButton(tester).onPressed, isNull);
  });

  testWidgets('the dialog fits a narrow phone', (tester) async {
    // setSurfaceSize rather than an outer MediaQuery: MaterialApp builds
    // its own from the view, so a wrapper is simply discarded.
    await tester.binding.setSurfaceSize(const Size(360, 700));
    addTearDown(() => tester.binding.setSurfaceSize(null));

    final recorder = _Recorder();
    await tester.pumpWidget(_harness(recorder));
    await _openAndPick(tester);

    expect(tester.takeException(), isNull);
    expect(tester.getSize(find.byKey(const ValueKey('gpx_name_field'))).width,
        lessThan(360));
  });

  testWidgets('a ride over midnight is a ride, not an error', (tester) async {
    // Nothing the user does triggers this: the file's own span is 22:30 to
    // 01:10, and comparing minutes-past-midnight refused it outright while the
    // form still said "read from the file".
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: recorder.client(
          inspect: _inspectBody(candidates: [
        _candidate(
            startedAt: '2024-08-12T22:30:00Z',
            endedAt: '2024-08-13T01:10:00Z'),
      ])),
    ));
    await _openAndPick(tester);

    expect(find.byKey(const ValueKey('gpx_crosses_midnight_note')),
        findsOneWidget);
    expect(find.textContaining('cannot be the same time'), findsNothing);
    expect(_confirmButton(tester).onPressed, isNotNull,
        reason: 'a night ride must be importable');
  });

  testWidgets('an edited time is sent as the same clock the server reads',
      (tester) async {
    // The field shows, and posts, the file's own UTC wall time. Showing the
    // device's local time instead sent 09:33 for a 07:33Z ride, which the
    // server stores as 09:33Z — the activity moves by the offset, silently.
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(recorder));
    await _openAndPick(tester);

    // Touch the date and accept it: enough to flip the form to "edited".
    await tester.tap(find.byKey(const ValueKey('gpx_date_field')));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(TextButton, 'OK'));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
    await tester.pumpAndSettle();

    expect(recorder.field('start_time'), '07:33');
    expect(recorder.field('end_time'), '10:37');
    expect(recorder.field('date'), '2024-08-12');
  });

  testWidgets('a file whose only track is unusable says why, on the pick step',
      (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: recorder.client(
          inspect: _inspectBody(candidates: [
        _candidate(errors: const ['Track has fewer than 2 points (1).']),
      ])),
    ));
    await _openAndPick(tester);

    expect(find.text('Track has fewer than 2 points (1).'), findsOneWidget);
    expect(find.byKey(const ValueKey('gpx_pick_file')), findsOneWidget,
        reason: 'a review step that can never be submitted is a dead end');
  });

  testWidgets('a server that cannot be reached leaves a way out',
      (tester) async {
    // The spinner used to keep turning with Cancel disabled, and the only
    // escape was tapping the barrier.
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: MockClient((_) async => throw http.ClientException('offline')),
    ));
    await _openAndPick(tester);

    expect(find.textContaining('Could not reach the server'), findsOneWidget);
    expect(
        tester
            .widget<TextButton>(find.widgetWithText(TextButton, 'Cancel'))
            .onPressed,
        isNotNull);
    expect(find.byType(CircularProgressIndicator), findsNothing);
  });

  testWidgets('a failed import leaves the review step usable', (tester) async {
    final recorder = _Recorder();
    var calls = 0;
    await tester.pumpWidget(_harness(
      recorder,
      client: MockClient((request) async {
        calls++;
        if (request.url.path.endsWith('/gpx/inspect')) {
          return http.Response(_inspectBody(), 200);
        }
        throw http.ClientException('offline');
      }),
    ));
    await _openAndPick(tester);
    await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
    await tester.pumpAndSettle();

    expect(calls, 2);
    expect(find.text('Import this track?'), findsOneWidget);
    expect(_confirmButton(tester).onPressed, isNotNull,
        reason: 'the user must be able to try again');
  });

  testWidgets('an unrecognised type says what it needs', (tester) async {
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(
      recorder,
      client: recorder.client(
          inspect: _inspectBody(candidates: [_candidate(type: null)])),
    ));
    await _openAndPick(tester);

    // An Import button sitting dead with no explanation is its own small
    // cruelty; every other missing field says "Required".
    expect(find.textContaining("The file doesn't say"), findsOneWidget);
    expect(_confirmButton(tester).onPressed, isNull);
  });

  testWidgets('a file already in hand skips the pick step and is inspected',
      (tester) async {
    // A .gpx opened from another app (issue #368) arrives with the dialog.
    FilePickerPlatform.instance =
        _FakeFilePickerPlatform(() => fail('the picker must not open'));
    final recorder = _Recorder();
    await tester.pumpWidget(_harness(recorder,
        initialFile: (name: 'shared.gpx', bytes: _gpxBytes)));
    await tester.tap(find.text('open'));
    await tester.pump();

    expect(find.byKey(const ValueKey('gpx_pick_file')), findsNothing);
    expect(find.text('Reading shared.gpx…'), findsOneWidget);

    await tester.pumpAndSettle();
    expect(recorder.requests.single.url.path,
        endsWith('/api/projects/Trip/activities/gpx/inspect'));
    expect(recorder.bodies.single, contains('filename="shared.gpx"'));
    expect(find.text('Import this track?'), findsOneWidget);
  });

  group('local times (issue #365)', () {
    final tokyo = _inspectBody(candidates: [
      _candidate(
          startedAt: '2024-08-12T00:00:00Z',
          endedAt: '2024-08-12T03:30:00Z',
          timezone: 'Asia/Tokyo',
          startLocal: '2024-08-12T09:00:00',
          endLocal: '2024-08-12T12:30:00'),
    ]);

    testWidgets('the wall clock at the start is prefilled and the zone named',
        (tester) async {
      final recorder = _Recorder();
      await tester
          .pumpWidget(_harness(recorder, client: recorder.client(inspect: tokyo)));
      await _openAndPick(tester);

      expect(
          find.descendant(
              of: find.byKey(const ValueKey('gpx_start_field')),
              matching: find.text('09:00')),
          findsOneWidget);
      expect(
          find.descendant(
              of: find.byKey(const ValueKey('gpx_end_field')),
              matching: find.text('12:30')),
          findsOneWidget);
      expect(find.textContaining('Asia/Tokyo'), findsOneWidget);
    });

    testWidgets('untouched times are still not sent, nor times_local',
        (tester) async {
      final recorder = _Recorder();
      await tester
          .pumpWidget(_harness(recorder, client: recorder.client(inspect: tokyo)));
      await _openAndPick(tester);
      await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
      await tester.pumpAndSettle();

      expect(recorder.sent('start_time'), isFalse);
      expect(recorder.sent('times_local'), isFalse);
    });

    testWidgets('an edited end time sends the wall clock, flagged local',
        (tester) async {
      final recorder = _Recorder();
      await tester
          .pumpWidget(_harness(recorder, client: recorder.client(inspect: tokyo)));
      await _openAndPick(tester);

      await tester.tap(find.byKey(const ValueKey('gpx_end_field')));
      await tester.pumpAndSettle();
      await tester.tap(find.widgetWithText(TextButton, 'OK'));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
      await tester.pumpAndSettle();

      expect(recorder.field('start_time'), '09:00');
      expect(recorder.field('end_time'), '12:30');
      expect(recorder.field('date'), '2024-08-12');
      expect(recorder.field('times_local'), 'true');
    });

    testWidgets('a route sends the clock it was given as local too',
        (tester) async {
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(
        recorder,
        client: recorder.client(
            inspect: _inspectBody(candidates: [
          _candidate(
              isRoute: true,
              hasTimes: false,
              startedAt: null,
              endedAt: null,
              timezone: 'Asia/Tokyo'),
        ])),
      ));
      await _openAndPick(tester);
      expect(find.textContaining('Asia/Tokyo'), findsOneWidget);

      for (final key in ['gpx_date_field', 'gpx_start_field', 'gpx_end_field']) {
        await tester.ensureVisible(find.byKey(ValueKey(key)));
        await tester.tap(find.byKey(ValueKey(key)));
        await tester.pumpAndSettle();
        // Both pickers open on 09:00, and an end equal to the start is
        // refused, so the end's minutes are moved to :30.
        if (key == 'gpx_end_field') {
          await tester.tap(find.byIcon(Icons.keyboard_outlined));
          await tester.pumpAndSettle();
          await tester.enterText(find.byType(TextField).last, '30');
          await tester.pumpAndSettle();
        }
        await tester.tap(find.text('OK'));
        await tester.pumpAndSettle();
      }
      expect(_confirmButton(tester).onPressed, isNotNull);
      await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
      await tester.pumpAndSettle();

      expect(recorder.field('times_local'), 'true');
    });

    testWidgets('a server that sends no local time keeps the UTC behaviour',
        (tester) async {
      // A server that predates #365: the UTC clock is shown and posted, with
      // no claim that it is local.
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(recorder));
      await _openAndPick(tester);

      expect(find.byKey(const ValueKey('gpx_timezone_note')), findsNothing);
      await tester.tap(find.byKey(const ValueKey('gpx_date_field')));
      await tester.pumpAndSettle();
      await tester.tap(find.widgetWithText(TextButton, 'OK'));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
      await tester.pumpAndSettle();

      expect(recorder.field('start_time'), '07:33');
      expect(recorder.sent('times_local'), isFalse);
    });
  });

  group('the precise type (issue #367)', () {
    testWidgets('a type outside the built-in five is shown and sent',
        (tester) async {
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(
        recorder,
        client: recorder.client(
            inspect: _inspectBody(candidates: [
          _candidate(type: 'Workout', typeExact: 'Kayaking'),
        ])),
      ));
      await _openAndPick(tester);

      expect(tester.takeException(), isNull);
      expect(find.text('Kayaking'), findsOneWidget);
      expect(_confirmButton(tester).onPressed, isNotNull);

      await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
      await tester.pumpAndSettle();
      expect(recorder.field('activity_type'), 'Kayaking');
    });

    testWidgets('picking Other on a Kayaking track is sent as exactly that',
        (tester) async {
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(
        recorder,
        client: recorder.client(
            inspect: _inspectBody(candidates: [
          _candidate(type: 'Workout', typeExact: 'Kayaking'),
        ])),
      ));
      await _openAndPick(tester);

      await tester.tap(find.byKey(const ValueKey('gpx_type_field')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Other').last);
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
      await tester.pumpAndSettle();
      expect(recorder.field('activity_type'), 'Workout');
      expect(recorder.field('activity_type_is_exact'), 'true');
    });

    testWidgets('a server without the field keeps the compatible type',
        (tester) async {
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(recorder));
      await _openAndPick(tester);
      await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
      await tester.pumpAndSettle();

      expect(recorder.field('activity_type'), 'ride');
    });
  });

  group('Import all (issue #367)', () {
    final three = _inspectBody(candidates: [
      _candidate(index: 0, name: 'Day 1'),
      _candidate(index: 1, name: 'Day 2'),
      _candidate(index: 2, name: 'Day 1 to Day 2', isConnection: true),
    ]);

    testWidgets('is offered with two importable tracks, and counts only them',
        (tester) async {
      final recorder = _Recorder();
      await tester.pumpWidget(
          _harness(recorder, client: recorder.client(inspect: three)));
      await _openAndPick(tester);

      expect(find.text('Import all 2 tracks'), findsOneWidget);
      expect(find.text('Connecting segment, not an activity'), findsOneWidget);

      // The connection cannot be picked.
      await tester.tap(find.byKey(const ValueKey('gpx_candidate_2')));
      await tester.pumpAndSettle();
      expect(find.text('Which track?'), findsOneWidget);
    });

    testWidgets('is not offered when only one track can be imported',
        (tester) async {
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(
        recorder,
        client: recorder.client(
            inspect: _inspectBody(candidates: [
          _candidate(index: 0, name: 'Day 1'),
          _candidate(index: 1, name: 'Link', isConnection: true),
        ])),
      ));
      await _openAndPick(tester);

      expect(find.byKey(const ValueKey('gpx_import_all')), findsNothing);
      // The one real track is simply opened.
      expect(find.text('Import this track?'), findsOneWidget);
    });

    testWidgets('a file whose only importable track is a connection opens nothing',
        (tester) async {
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(
        recorder,
        client: recorder.client(
            inspect: _inspectBody(candidates: [
          _candidate(
              index: 0,
              name: 'Day 1',
              errors: const ['Track has fewer than 2 points (1).']),
          _candidate(index: 1, name: 'Link', isConnection: true),
        ])),
      ));
      await _openAndPick(tester);

      expect(find.text('Import this track?'), findsNothing);
      expect(find.text('Import a GPX file'), findsOneWidget);
      expect(find.byKey(const ValueKey('gpx_import_confirm')), findsNothing);
      expect(find.textContaining('fewer than 2 points'), findsOneWidget);
      expect(find.textContaining('only connecting segments'), findsNothing);
    });

    testWidgets('a file of connections alone opens nothing', (tester) async {
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(
        recorder,
        client: recorder.client(
            inspect: _inspectBody(candidates: [
          _candidate(index: 0, name: 'Link', isConnection: true),
          _candidate(index: 1, name: 'Link 2', isConnection: true),
        ])),
      ));
      await _openAndPick(tester);

      expect(find.text('Import this track?'), findsNothing);
      expect(find.text('Which track?'), findsNothing);
      expect(find.textContaining('no importable track'), findsOneWidget);
    });

    testWidgets('posts the file alone to import-gpx-tracks and reports skips',
        (tester) async {
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(
        recorder,
        client: recorder.client(
            inspect: three,
            importAll: jsonEncode({
              'imported': [
                {'activity_id': -5, 'name': 'Day 1'}
              ],
              'skipped': [
                {'track_index': 1, 'name': 'Day 2', 'duplicate_of': -3}
              ],
            })),
      ));
      await _openAndPick(tester);
      await tester.tap(find.byKey(const ValueKey('gpx_import_all')));
      await tester.pumpAndSettle();

      expect(recorder.requests.last.url.path,
          endsWith('/api/projects/Trip/activities/import-gpx-tracks'));
      expect(recorder.sent('track_index'), isFalse);
      expect(recorder.sent('activity_name'), isFalse);
      expect(recorder.result!.activityIds, [-5]);
      expect(recorder.result!.skipped, 1);
    });

    // #716: a plan refusal is not something wrong with the file. It used to be
    // listed among the file's errors; it now opens the upgrade sheet once, and
    // the choice stays open behind it.
    testWidgets('a 402 opens one sheet, not an error, and leaves the choice open',
        (tester) async {
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(
        recorder,
        client: recorder.client(
            inspect: three,
            importAll: jsonEncode({
              'detail': 'This would make the trip longer than your plan allows.',
              'code': 'quota_exceeded',
            }),
            importStatus: 402),
      ));
      await _openAndPick(tester);
      await tester.tap(find.byKey(const ValueKey('gpx_import_all')));
      await tester.pumpAndSettle();

      expect(find.byType(PlanPicker), findsOneWidget);
      expect(
          find.descendant(
              of: find.byType(GpxImportDialog),
              matching: find.textContaining('longer than your plan')),
          findsNothing);
      expect(find.text('Which track?'), findsOneWidget);
      expect(recorder.result, isNull);

      Navigator.of(tester.element(find.byType(PlanPicker))).pop();
      await tester.pumpAndSettle();
      expect(find.byType(PlanPicker), findsNothing);
      expect(find.textContaining('longer than your plan'), findsNothing);
      expect(find.text('Which track?'), findsOneWidget);
    });

    testWidgets('a 402 on a single track opens one sheet and keeps the review',
        (tester) async {
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(
        recorder,
        client: recorder.client(
            import: jsonEncode({
              'detail': 'This would make the trip longer than your plan allows.',
              'code': 'quota_exceeded',
              'resource': 'trip_days',
            }),
            importStatus: 402),
      ));
      await _openAndPick(tester);
      await tester.tap(find.byKey(const ValueKey('gpx_import_confirm')));
      await tester.pumpAndSettle();

      expect(find.byType(PlanPicker), findsOneWidget);
      expect(
          find.descendant(
              of: find.byType(GpxImportDialog),
              matching: find.textContaining('longer than your plan')),
          findsNothing);
      expect(find.text('Import this track?'), findsOneWidget);
      expect(recorder.result, isNull);
    });

    testWidgets('a 400 naming untimed tracks is shown', (tester) async {
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(
        recorder,
        client: recorder.client(
            inspect: three,
            importAll: jsonEncode({
              'detail': {
                'errors': ['"Day 2" has no times. Import it on its own.']
              }
            }),
            importStatus: 400),
      ));
      await _openAndPick(tester);
      await tester.tap(find.byKey(const ValueKey('gpx_import_all')));
      await tester.pumpAndSettle();

      expect(find.textContaining('has no times'), findsOneWidget);
      expect(find.text('Which track?'), findsOneWidget);
    });
  });
  group('a session-ended 401', () {
    http.Response sessionEnded() => http.Response('{"detail":"Session expired"}', 401,
        headers: {'www-authenticate': 'Bearer error="invalid_token"'});

    Future<int> pickWith(WidgetTester tester, http.Response answer) async {
      var fired = 0;
      final recorder = _Recorder();
      await tester.pumpWidget(_harness(recorder,
          client: MockClient((_) async => answer),
          onSessionEnded: () => fired++));
      await _openAndPick(tester);
      return fired;
    }

    testWidgets('on the GPX upload fires onSessionEnded, and the dialog '
        'still shows its usual refusal', (tester) async {
      final fired = await pickWith(tester, sessionEnded());

      expect(fired, 1);
      expect(find.textContaining('Session expired'), findsOneWidget);
    });

    testWidgets('a plain 401 does not fire it', (tester) async {
      final fired = await pickWith(tester, http.Response('{"detail":"Bad credentials"}', 401));

      expect(fired, 0);
      expect(find.textContaining('Bad credentials'), findsOneWidget);
    });

    testWidgets('a 404 does not fire it', (tester) async {
      final fired = await pickWith(tester, http.Response('{"detail":"no"}', 404));

      expect(fired, 0);
    });
  });
}
