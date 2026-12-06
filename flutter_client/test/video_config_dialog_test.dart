// Widget tests for the trip-video dialog (docs/plans/TRIP_VIDEO_PLAN.md, U7): the
// consent dialog on an encrypted trip (geometry sent only after "Send and
// continue", nothing on "Decline"), the upgrade message on a 402 and the
// unavailable state; tracks /meta deferred fetched with progress; and no way
// to close the dialog while a job is being created (U7a); and the preview
// (docs/plans/VIDEO_PREVIEW_PLAN.md, U4): its messages, deadlines on a fake clock,
// the out-of-date state, a 360 dp phone, and one consent for preview and video;
// and the preview when no video can be made, whose consent keeps that (F-a)
// and brings the real clip counts of an encrypted trip (F2-1); and the length
// options (docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md, U6): 10 s, Full trip /
// Selection only, Real-time with its length line and why it is off, the 90 s
// preview caption, a declined scope switch, a declined or undecryptable full
// trip that still offers the selection (review I1-1), an older server, and the
// whole dialog on a 360 dp phone; and the format
// (docs/plans/MOBILE_VIDEO_FORMAT_PLAN.md, U4): Wide / Mobile only when the plan
// lists Mobile, what is sent, and the preview box's shape and size.
//
// The dialog shows a CircularProgressIndicator while busy, so pumpAndSettle
// would never return then: fixed frames are pumped instead.

import 'dart:async';
import 'dart:convert';
import 'dart:math' show max;

import 'package:material_ui/material_ui.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/design_tokens.dart' show kFontFamily;
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/video_config_dialog.dart';
import 'package:traxjourney_client/src/projects/video_consent_dialog.dart';
import 'package:traxjourney_client/src/projects/video_job_notifier.dart';
import 'package:traxjourney_client/src/projects/video_preview_image.dart';
import 'package:traxjourney_client/src/projects/video_selection.dart';

import 'helpers/real_fonts.dart';

http.Response _json(int status, Object body) => http.Response(
      jsonEncode(body),
      status,
      headers: {'content-type': 'application/json'},
    );

const _quotaOne = {'limit': 1, 'used': 0, 'remaining': 1};
const _quotaNone = {'limit': 1, 'used': 1, 'remaining': 0};
const _quotaUnlimited = {'limit': null, 'used': 0, 'remaining': null};

/// A real-time video of [days] days at [s] seconds a day, roughly as
/// `src/video/options.py` computes it: the days' seconds plus about 4 s of
/// cards, at least 10 s; null over 180 s or with no day.
double? _realTimeLength(int days, double s) {
  if (days == 0) return null;
  final total = max(10.0, days * s + 4.0);
  return total > 180 ? null : total;
}

/// `real_time_lengths` for [days] days, every 0.5 s step as the server sends.
Map<String, double?> _realTimeLengths(int days) => {
      for (var k = 1; k <= 20; k++)
        (k / 2).toStringAsFixed(1): _realTimeLength(days, k / 2),
    };

/// A current server's plan of a 4-day trip. [olderServer]: a server older
/// than VIDEO_LENGTH_OPTIONS_PLAN, without 10 s, `days` or
/// `real_time_lengths`. [formats]: the `formats` it lists, none when null.
Map<String, dynamic> _plan(
        {bool available = true,
        List<int> res = const [720],
        Map<String, dynamic> quota = _quotaOne,
        bool olderServer = false,
        List<String>? formats}) =>
    {
      'formats': ?formats,
      'available': available,
      'length_s': 60,
      'legs': 4,
      'clips': [],
      'clip_counts': {if (!olderServer) '10': 1, '30': 2, '60': 4, '90': 4},
      if (!olderServer) ...{
        'days': 4,
        'real_time_lengths': _realTimeLengths(4),
      },
      'skipped': [],
      'consent_required': [],
      'quota': quota,
      'resolutions': res,
    };

final _consent409 = {
  'detail': {
    'code': 'consent_required',
    'message': 'This trip is encrypted.',
    'consent_required': [7],
  }
};

const _track = '_p~iF~ps|U_ulLnnqC_mqNvxq`@';

List<Map<String, dynamic>> _activities() => [
      {
        'id': 7,
        'map': {'summary_polyline': _track},
      },
    ];

Future<void> _frames(WidgetTester tester) async {
  for (var i = 0; i < 8; i++) {
    await tester.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  late List<http.Request> sent;
  late int? startedJob;

  Future<void> open(WidgetTester tester,
      Future<http.Response> Function(http.Request) handler,
      {List<Map<String, dynamic>> Function() activities = _activities,
      TrackFetcher? fetchTrack,
      VideoSelection? selection,
      ThemeData? theme,
      DateTime Function()? now,
      Future<void> Function(Duration)? wait}) async {
    sent = [];
    startedJob = null;
    final client = ApiClient(httpClient: MockClient((req) async {
      sent.add(req);
      return handler(req);
    }))
      ..setToken('jwt');
    await tester.pumpWidget(MaterialApp(
      theme: theme,
      home: Builder(
        builder: (context) => Scaffold(
          body: TextButton(
            onPressed: () => showDialog<void>(
              context: context,
              builder: (_) => VideoConfigDialog(
                projectRef: const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner'),
                activities: activities,
                onStarted: (id) => startedJob = id,
                client: client,
                reveal: (v) async => v,
                fetchTrack: fetchTrack,
                selection: selection,
                now: now,
                wait: wait,
              ),
            ),
            child: const Text('open'),
          ),
        ),
      ),
    ));
    await tester.tap(find.text('open'));
    await _frames(tester);
  }

  bool hasGeometry(http.Request r) =>
      (jsonDecode(r.body) as Map).containsKey('decrypted_geometry');

  testWidgets('shows lengths with clip counts, resolutions and the quota',
      (tester) async {
    await open(tester, (_) async => _json(200, _plan()));
    expect(find.text('30 s'), findsOneWidget);
    expect(find.text('60 s'), findsOneWidget);
    expect(find.text('90 s'), findsOneWidget);
    expect(find.text('2 clips'), findsOneWidget);
    expect(find.text('720p'), findsOneWidget);
    expect(find.text('1080p'), findsNothing);
    expect(find.text('1080p is available on paid plans.'), findsOneWidget);
    expect(find.text('1 of 1 video left this month.'), findsOneWidget);
  });

  testWidgets('encrypted trip: decline sends nothing and closes', (tester) async {
    await open(tester, (_) async => _json(409, _consent409));
    expect(find.byType(VideoConsentDialog), findsOneWidget);
    expect(find.textContaining('deleted as soon as it finishes'), findsOneWidget);

    await tester.tap(find.text('Decline'));
    await _frames(tester);

    expect(find.byType(VideoConsentDialog), findsNothing);
    expect(find.byType(VideoConfigDialog), findsNothing);
    expect(sent, hasLength(1));
    expect(hasGeometry(sent.single), isFalse);
  });

  testWidgets('encrypted trip: geometry is sent only after accepting, then '
      'the video is created with it', (tester) async {
    await open(tester, (req) async {
      if (!hasGeometry(req)) return _json(409, _consent409);
      return req.url.path.endsWith('/plan')
          ? _json(200, _plan())
          : _json(201, {'job_id': 11});
    });
    expect(find.byType(VideoConsentDialog), findsOneWidget);
    expect(sent.where(hasGeometry), isEmpty);

    await tester.tap(find.text('Send and continue'));
    await _frames(tester);

    expect(sent, hasLength(2));
    final geometry = (jsonDecode(sent.last.body) as Map)['decrypted_geometry'];
    expect(geometry, {'7': _track});
    expect(find.text('Includes 1 decrypted track, deleted after the render.'),
        findsOneWidget);

    await tester.tap(find.widgetWithText(FilledButton, 'Create video'));
    await _frames(tester);

    expect(sent.last.url.path, '/api/projects/Trip/video');
    expect((jsonDecode(sent.last.body) as Map)['decrypted_geometry'],
        {'7': _track});
    expect(startedJob, 11);
    expect(find.byType(VideoConfigDialog), findsNothing);
  });

  testWidgets('402 shows the upgrade message', (tester) async {
    await open(tester, (req) async {
      if (req.url.path.endsWith('/plan')) return _json(200, _plan());
      return _json(402, {
        'detail': 'Your plan includes 1 video per month. Upgrade to make more.',
        'code': 'quota_exceeded',
        'resource': 'videos',
        'plan': 'free',
        'limit': 1,
        'used': 1,
        'needed': 2,
      });
    });
    await tester.tap(find.widgetWithText(FilledButton, 'Create video'));
    await _frames(tester);

    expect(find.text('Your plan includes 1 video per month. Upgrade to make more.'),
        findsOneWidget);
    expect(find.text('See plans'), findsOneWidget);
    expect(startedJob, isNull);
    final create = tester.widget<FilledButton>(
        find.widgetWithText(FilledButton, 'Create video'));
    expect(create.onPressed, isNull);
  });

  testWidgets('unavailable: says so and cannot create', (tester) async {
    await open(tester, (_) async => _json(200, _plan(available: false)));
    expect(find.textContaining("Video rendering isn't available"), findsOneWidget);
    final create = tester.widget<FilledButton>(
        find.widgetWithText(FilledButton, 'Create video'));
    expect(create.onPressed, isNull);
  });

  group('refused early (F-b)', () {
    Map<String, dynamic> consent409({
      Map<String, dynamic> quota = _quotaOne,
      bool available = true,
    }) =>
        {
          'detail': {
            ...(_consent409['detail'] as Map),
            'quota': quota,
            'available': available,
          }
        };

    Future<http.Response> Function(http.Request) noGeometry(
            http.Response response) =>
        (req) async {
          expect(hasGeometry(req), isFalse,
              reason: 'no decrypted geometry may leave the device');
          return response;
        };

    void expectCreateDisabled(WidgetTester tester) {
      final create = tester.widget<FilledButton>(
          find.widgetWithText(FilledButton, 'Create video'));
      expect(create.onPressed, isNull);
    }

    testWidgets('no video left on an encrypted trip: says so, no consent, '
        'cannot create', (tester) async {
      var fetched = 0;
      await open(
          tester,
          noGeometry(_json(200, {
            ..._plan(quota: _quotaNone),
            'legs': 0,
            'clip_counts': {'30': 0, '60': 0, '90': 0},
          })),
          fetchTrack: (_) async {
        fetched++;
        return null;
      });
      expect(find.byType(VideoConsentDialog), findsNothing);
      expect(find.text("You've used all 1 video your plan includes this month."),
          findsOneWidget);
      expectCreateDisabled(tester);
      expect(fetched, 0);
      expect(sent, hasLength(1));
    });

    testWidgets('a 409 with no video left: says so, no consent',
        (tester) async {
      await open(tester, noGeometry(_json(409, consent409(quota: _quotaNone))));
      expect(find.byType(VideoConsentDialog), findsNothing);
      expect(find.textContaining("You've used all 1 video"), findsOneWidget);
      expectCreateDisabled(tester);
      expect(sent, hasLength(1));
    });

    testWidgets('a 409 that says unavailable: says so, no consent',
        (tester) async {
      await open(tester, noGeometry(_json(409, consent409(available: false))));
      expect(find.byType(VideoConsentDialog), findsNothing);
      expect(find.textContaining("Video rendering isn't available"),
          findsOneWidget);
      expectCreateDisabled(tester);
      expect(sent, hasLength(1));
    });

    testWidgets('unlimited quota on an encrypted trip still asks consent and '
        'creates', (tester) async {
      await open(tester, (req) async {
        if (!hasGeometry(req)) {
          return _json(409, consent409(quota: _quotaUnlimited));
        }
        return req.url.path.endsWith('/plan')
            ? _json(200, _plan(quota: _quotaUnlimited))
            : _json(201, {'job_id': 21});
      });
      expect(find.byType(VideoConsentDialog), findsOneWidget);
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);
      expect(find.text('Unlimited videos on your plan.'), findsOneWidget);

      await tester.tap(find.widgetWithText(FilledButton, 'Create video'));
      await _frames(tester);
      expect(startedJob, 21);
    });
  });

  group('U7a', () {
    // /meta deferred 7's polyline: the consent step has to fetch it.
    List<Map<String, dynamic>> deferred() => [
          {
            'id': 7,
            'map': {'summary_polyline': null},
          },
        ];

    Future<http.Response> consentOnCreate(http.Request req) async {
      if (req.url.path.endsWith('/plan')) return _json(200, _plan());
      return hasGeometry(req)
          ? _json(201, {'job_id': 12})
          : _json(409, _consent409);
    }

    bool isCreate(http.Request r) => r.url.path == '/api/projects/Trip/video';

    testWidgets('Cancel, Escape and back do nothing while the job is being '
        'created; the job is then reported', (tester) async {
      final created = Completer<http.Response>();
      await open(tester, (req) async {
        if (req.url.path.endsWith('/plan')) return _json(200, _plan());
        return created.future;
      });
      await tester.tap(find.widgetWithText(FilledButton, 'Create video'));
      await _frames(tester);

      final cancel =
          tester.widget<TextButton>(find.widgetWithText(TextButton, 'Cancel'));
      expect(cancel.onPressed, isNull);
      await tester.sendKeyEvent(LogicalKeyboardKey.escape);
      await _frames(tester);
      await tester.binding.handlePopRoute();
      await _frames(tester);
      expect(find.byType(VideoConfigDialog), findsOneWidget);

      created.complete(_json(201, {'job_id': 13}));
      await _frames(tester);
      expect(startedJob, 13);
      expect(find.byType(VideoConfigDialog), findsNothing);
    });

    testWidgets('a deferred track is fetched with progress shown and sent '
        'decrypted', (tester) async {
      final gate = Completer<Map<String, dynamic>?>();
      await open(tester, consentOnCreate,
          activities: deferred, fetchTrack: (_) => gate.future);
      await tester.tap(find.widgetWithText(FilledButton, 'Create video'));
      await _frames(tester);
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);
      expect(find.text('Decrypting tracks on this device: 0 of 1'),
          findsOneWidget);

      gate.complete({
        'id': 7,
        'map': {'summary_polyline': _track},
      });
      await _frames(tester);
      expect((jsonDecode(sent.last.body) as Map)['decrypted_geometry'],
          {'7': _track});
      expect(startedJob, 12);
    });

    testWidgets('Cancel while tracks are being fetched sends no job',
        (tester) async {
      final gate = Completer<Map<String, dynamic>?>();
      await open(tester, consentOnCreate,
          activities: deferred, fetchTrack: (_) => gate.future);
      await tester.tap(find.widgetWithText(FilledButton, 'Create video'));
      await _frames(tester);
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);
      expect(sent.where(isCreate), hasLength(1));

      await tester.tap(find.widgetWithText(TextButton, 'Cancel'));
      await _frames(tester);
      expect(find.byType(VideoConfigDialog), findsNothing);

      gate.complete({
        'id': 7,
        'map': {'summary_polyline': _track},
      });
      await _frames(tester);
      expect(sent.where(isCreate), hasLength(1),
          reason: 'only the create the 409 answered');
      expect(startedJob, isNull);
    });

    testWidgets('a failed track fetch sends nothing and says so',
        (tester) async {
      await open(tester, consentOnCreate,
          activities: deferred,
          fetchTrack: (_) async => throw Exception('offline'));
      await tester.tap(find.widgetWithText(FilledButton, 'Create video'));
      await _frames(tester);
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);

      expect(find.textContaining("Couldn't load this trip's encrypted tracks"),
          findsOneWidget);
      expect(sent.where(hasGeometry), isEmpty);
      expect(startedJob, isNull);
    });
  });

  group('camera (#518 D1)', () {
    const zoomOut = 'Zoom out for flights and long legs';

    Future<http.Response> ok(http.Request req) async =>
        req.url.path.endsWith('/plan')
            ? _json(200, _plan())
            : _json(201, {'job_id': 31});

    Object? cameraOf(http.Request r) => (jsonDecode(r.body) as Map)['camera'];

    Future<void> tapText(WidgetTester tester, String text) async {
      await tester.ensureVisible(find.text(text));
      await tester.tap(find.text(text));
      await _frames(tester);
    }

    Future<void> create(WidgetTester tester) async {
      await tester.tap(find.widgetWithText(FilledButton, 'Create video'));
      await _frames(tester);
    }

    testWidgets('defaults to Variable and sends "variable"', (tester) async {
      await open(tester, ok);
      expect(find.text('Follow'), findsOneWidget);
      expect(find.text('Overview'), findsOneWidget);
      expect(find.text('Fixed zoom'), findsOneWidget);
      expect(find.text('Zooms in and out to follow each leg.'), findsOneWidget);
      expect(cameraOf(sent.single), 'variable');

      await create(tester);
      expect(sent.last.url.path, '/api/projects/Trip/video');
      expect(cameraOf(sent.last), 'variable');
      expect(startedJob, 31);
    });

    testWidgets('the zoom-out switch shows only with Fixed zoom, on by default',
        (tester) async {
      await open(tester, ok);
      expect(find.text(zoomOut), findsNothing);

      await tapText(tester, 'Overview');
      expect(find.text(zoomOut), findsNothing);
      expect(find.text('Shows the whole trip; only the marker moves.'),
          findsOneWidget);

      await tapText(tester, 'Fixed zoom');
      expect(find.text(zoomOut), findsOneWidget);
      expect(tester.widget<SwitchListTile>(find.byType(SwitchListTile)).value,
          isTrue);

      await tapText(tester, 'Follow');
      expect(find.text(zoomOut), findsNothing);
    });

    for (final (label, off, camera) in [
      ('Overview', false, 'overview'),
      ('Fixed zoom', false, 'fixed'),
      ('Fixed zoom', true, 'fixed_strict'),
    ]) {
      testWidgets('$label${off ? ' without zoom-out' : ''} sends "$camera"',
          (tester) async {
        await open(tester, ok);
        await tapText(tester, label);
        if (off) await tapText(tester, zoomOut);
        await create(tester);
        expect(sent.last.url.path, '/api/projects/Trip/video');
        expect(cameraOf(sent.last), camera);
        expect(startedJob, 31);
      });
    }

    testWidgets('the choice survives the consent step', (tester) async {
      await open(tester, (req) async {
        if (req.url.path.endsWith('/plan')) return _json(200, _plan());
        return hasGeometry(req)
            ? _json(201, {'job_id': 32})
            : _json(409, _consent409);
      });
      await tapText(tester, 'Fixed zoom');
      await tapText(tester, zoomOut);
      await create(tester);
      expect(find.byType(VideoConsentDialog), findsOneWidget);

      await tester.tap(find.text('Send and continue'));
      await _frames(tester);
      expect(hasGeometry(sent.last), isTrue);
      expect(cameraOf(sent.last), 'fixed_strict');
      expect(startedJob, 32);
    });

    group('each option fits on one line on a phone (F-c)', () {
      // Widget tests otherwise draw every glyph a full em wide, which would
      // report wrapping even for text that fits in the real Inter font the
      // app renders with (see welcome_screen_price_layout_test.dart).
      setUpAll(loadRealFonts);

      for (final size in [const Size(360, 640), const Size(800, 600)]) {
        testWidgets(
            'titles render on one line at '
            '${size.width.toInt()}x${size.height.toInt()}', (tester) async {
          tester.view.physicalSize = size;
          tester.view.devicePixelRatio = 1.0;
          addTearDown(tester.view.resetPhysicalSize);
          addTearDown(tester.view.resetDevicePixelRatio);

          await open(tester, ok,
              theme: ThemeData(fontFamily: kFontFamily));
          expect(tester.takeException(), isNull);

          for (final label in ['Follow', 'Overview', 'Fixed zoom']) {
            final paragraph =
                tester.renderObject<RenderParagraph>(find.text(label));
            final singleLine = TextPainter(
              text: TextSpan(text: label, style: paragraph.text.style),
              textDirection: TextDirection.ltr,
              textScaler: paragraph.textScaler,
            )..layout();
            expect(paragraph.size.height,
                moreOrLessEquals(singleLine.height, epsilon: 0.5),
                reason: '"$label" wrapped onto more than one line');
          }
        });
      }
    });
  });

  group('preview (#519 U4)', () {
    // A 1x1 PNG: the widget-test engine decodes it, and on Android/iOS
    // Image.memory shows the server's WebP the same way.
    final png = base64Decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0l'
        'EQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=');
    late DateTime t;

    /// How far the fake clock moves on each poll.
    late Duration step;
    late String status;

    setUp(() {
      t = DateTime.utc(2026, 9, 30, 12);
      step = kPreviewPollInterval;
      status = 'done';
    });

    Map<String, dynamic> body(http.Request r) =>
        jsonDecode(r.body) as Map<String, dynamic>;

    bool isPreviewCreate(http.Request r) =>
        r.method == 'POST' && r.url.path == '/api/projects/Trip/video/preview';

    /// Plan ([plan], else one allowing [res]), preview 9 (whose status is
    /// [status]) and its bytes, video 50. With [consentOn], a POST to a path
    /// ending so without geometry is 409.
    Future<http.Response> Function(http.Request) server(
            {List<int> res = const [720],
            String? consentOn,
            Map<String, dynamic>? plan}) =>
        (req) async {
          final path = req.url.path;
          if (consentOn != null &&
              req.method == 'POST' &&
              path.endsWith(consentOn) &&
              !hasGeometry(req)) {
            return _json(409, {
              'detail': {
                ...(_consent409['detail'] as Map),
                'quota': _quotaOne,
                'available': true,
                if (path.endsWith('/preview')) 'previews_left': 10,
              }
            });
          }
          if (path.endsWith('/plan')) {
            return _json(200, plan ?? _plan(res: res));
          }
          if (path.endsWith('/video/preview')) return _json(201, {'job_id': 9});
          if (path.endsWith('/video/preview/9/bytes')) {
            return http.Response.bytes(png, 200,
                headers: {'content-type': 'image/webp'});
          }
          if (path.endsWith('/video/preview/9')) {
            return _json(200, {'status': status});
          }
          return _json(201, {'job_id': 50});
        };

    Future<void> openPreview(
        WidgetTester tester, Future<http.Response> Function(http.Request) h,
        {ThemeData? theme}) async {
      await open(tester, h,
          theme: theme,
          now: () => t,
          wait: (_) {
            t = t.add(step);
            return Future<void>.delayed(const Duration(milliseconds: 50));
          });
    }

    Future<void> tapPreview(WidgetTester tester) async {
      await tester.ensureVisible(find.text('Preview'));
      await tester.tap(find.text('Preview'));
      await _frames(tester);
    }

    Future<void> tapText(WidgetTester tester, String text) async {
      await tester.ensureVisible(find.text(text));
      await tester.tap(find.text(text));
      await _frames(tester);
    }

    testWidgets('waiting, then rendering, then the preview with its caption',
        (tester) async {
      status = 'pending';
      await openPreview(tester, server());
      expect(find.byType(VideoPreviewImage), findsNothing);

      await tapPreview(tester);
      expect(find.text('Waiting for a worker…'), findsOneWidget);
      expect(
          tester
              .widget<ButtonStyleButton>(find.ancestor(
                  of: find.text('Preview'),
                  matching: find.byWidgetPredicate(
                      (w) => w is ButtonStyleButton)))
              .onPressed,
          isNull,
          reason: 'one preview at a time');

      status = 'running';
      await _frames(tester);
      expect(find.text('Rendering preview…'), findsOneWidget);

      status = 'done';
      await _frames(tester);
      expect(find.byType(VideoPreviewImage), findsOneWidget);
      expect(find.text('Low-resolution preview'), findsOneWidget);
      expect(tester.widget<VideoPreviewImage>(find.byType(VideoPreviewImage))
          .dimmed, isFalse);
    });

    testWidgets('gives up waiting for a worker, and on a long render; says '
        'when it failed', (tester) async {
      step = const Duration(minutes: 1);
      status = 'pending';
      await openPreview(tester, server());
      await tapPreview(tester);
      await _frames(tester);
      expect(find.text('Workers are busy — try again later'), findsOneWidget);

      status = 'running';
      await tapPreview(tester);
      await _frames(tester);
      expect(find.text('The preview took too long — try again'),
          findsOneWidget);

      status = 'failed';
      await tapPreview(tester);
      expect(find.text("The preview couldn't be made — try again"),
          findsOneWidget);
      expect(find.byType(VideoPreviewImage), findsNothing);
    });

    testWidgets('out of date after a length, camera or resolution change',
        (tester) async {
      await openPreview(tester, server(res: const [720, 1080]));
      await tapPreview(tester);
      expect(find.text('Low-resolution preview'), findsOneWidget);
      expect(body(sent.singleWhere(isPreviewCreate))['height'], 1080);

      bool dimmed() => tester
          .widget<VideoPreviewImage>(find.byType(VideoPreviewImage))
          .dimmed;
      const stale = 'Preview is for the previous settings';

      for (final (change, back) in [
        ('30 s', '60 s'),
        ('Overview', 'Follow'),
        ('720p', '1080p'),
      ]) {
        await tapText(tester, change);
        expect(find.text(stale), findsOneWidget, reason: change);
        expect(dimmed(), isTrue, reason: change);
        await tapText(tester, back);
        expect(find.text(stale), findsNothing, reason: back);
        expect(dimmed(), isFalse, reason: back);
      }
    });

    testWidgets('429 says when to try again; 503 says unavailable',
        (tester) async {
      var answer = _json(429, {
        'detail': {
          'code': 'preview_rate_limited',
          'message': 'You can make 10 previews an hour.',
          'limit': 10,
          'retry_after_s': 130,
        }
      });
      await openPreview(tester, (req) async =>
          req.url.path.endsWith('/plan') ? _json(200, _plan()) : answer);
      await tapPreview(tester);
      expect(find.text('Too many previews — try again in 3 min'),
          findsOneWidget);

      answer = _json(503, {'detail': 'Previews are not available right now'});
      await tapPreview(tester);
      expect(find.text('Preview unavailable'), findsOneWidget);
      final create = tester.widget<FilledButton>(
          find.widgetWithText(FilledButton, 'Create video'));
      expect(create.onPressed, isNotNull);
    });

    for (final noneLeft in [false, true]) {
      testWidgets(
          'the preview box fits a 360 dp phone'
          '${noneLeft ? ' with no video left' : ''}', (tester) async {
        tester.view.physicalSize = const Size(360, 640);
        tester.view.devicePixelRatio = 1.0;
        addTearDown(tester.view.resetPhysicalSize);
        addTearDown(tester.view.resetDevicePixelRatio);

        await openPreview(
            tester, server(plan: noneLeft ? _plan(quota: _quotaNone) : null));
        if (noneLeft) {
          expect(find.textContaining("You've used all 1 video"), findsOneWidget);
        }
        await tapPreview(tester);
        await tester.ensureVisible(find.byType(VideoPreviewImage));
        await _frames(tester);
        expect(tester.takeException(), isNull);

        final box = tester.getRect(find.ancestor(
            of: find.byType(VideoPreviewImage),
            matching: find.byType(AspectRatio)));
        final dialog = tester.getRect(find.byType(AlertDialog));
        expect(box.left, greaterThanOrEqualTo(dialog.left));
        expect(box.right, lessThanOrEqualTo(dialog.right));
        expect(box.width, greaterThan(200));
        expect(box.height, moreOrLessEquals(box.width * 9 / 16, epsilon: 0.5));
      });
    }

    testWidgets('consent given for the plan covers the preview and the video',
        (tester) async {
      await openPreview(tester, server(consentOn: ''));
      expect(find.byType(VideoConsentDialog), findsOneWidget);
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);

      await tapPreview(tester);
      expect(find.byType(VideoConsentDialog), findsNothing);
      expect(find.text('Low-resolution preview'), findsOneWidget);
      expect((body(sent.singleWhere(isPreviewCreate))['decrypted_geometry']
          as Map), {'7': _track});

      await tester.tap(find.widgetWithText(FilledButton, 'Create video'));
      await _frames(tester);
      expect(find.byType(VideoConsentDialog), findsNothing);
      expect(body(sent.last)['decrypted_geometry'], {'7': _track});
      expect(startedJob, 50);
    });

    testWidgets("a preview's 409 asks consent once, then the video reuses it",
        (tester) async {
      await openPreview(tester, server(consentOn: '/video/preview'));
      await tapPreview(tester);
      expect(find.byType(VideoConsentDialog), findsOneWidget);
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);

      expect(find.text('Low-resolution preview'), findsOneWidget);
      final previews = sent.where(isPreviewCreate).toList();
      expect(previews, hasLength(2));
      expect(hasGeometry(previews.first), isFalse);
      expect(body(previews.last)['decrypted_geometry'], {'7': _track});

      await tester.tap(find.widgetWithText(FilledButton, 'Create video'));
      await _frames(tester);
      expect(find.byType(VideoConsentDialog), findsNothing);
      expect(sent.last.url.path, '/api/projects/Trip/video');
      expect(body(sent.last)['decrypted_geometry'], {'7': _track});
      expect(startedJob, 50);
    });

    group('when no video can be made (F-a)', () {
      ButtonStyleButton button(WidgetTester tester, String label) =>
          tester.widget<ButtonStyleButton>(find.ancestor(
              of: find.text(label),
              matching:
                  find.byWidgetPredicate((w) => w is ButtonStyleButton)));

      for (final (name, plan, notice) in [
        (
          'no video left',
          _plan(quota: _quotaNone),
          "You've used all 1 video your plan includes this month."
        ),
        (
          'video rendering unavailable',
          _plan(available: false),
          "Video rendering isn't available right now. Please try again later."
        ),
      ]) {
        testWidgets('$name: the notice, the options and a working Preview; '
            'Create video disabled', (tester) async {
          await openPreview(tester, server(plan: plan));
          expect(find.text(notice), findsOneWidget);
          expect(find.text('60 s'), findsOneWidget);
          expect(find.text('720p'), findsOneWidget);
          expect(find.text('Follow'), findsOneWidget);
          expect(button(tester, 'Create video').onPressed, isNull);
          expect(button(tester, 'Preview').onPressed, isNotNull);

          await tapPreview(tester);
          expect(find.text('Low-resolution preview'), findsOneWidget);
          expect(sent.where(isPreviewCreate), hasLength(1));
          expect(find.text(notice), findsOneWidget);
          expect(button(tester, 'Create video').onPressed, isNull);
        });
      }

      for (final (name, plan, notice) in [
        (
          'no video left',
          _plan(quota: _quotaNone),
          "You've used all 1 video your plan includes this month."
        ),
        (
          'video rendering unavailable',
          _plan(available: false),
          "Video rendering isn't available right now. Please try again later."
        ),
      ]) {
        for (final accept in [true, false]) {
          testWidgets(
              '$name: still so after '
              "${accept ? 'accepting' : 'declining'} a preview's consent "
              '(F1-1)', (tester) async {
            await openPreview(
                tester, server(plan: plan, consentOn: '/video/preview'));
            await tapPreview(tester);
            expect(find.byType(VideoConsentDialog), findsOneWidget);
            await tester
                .tap(find.text(accept ? 'Send and continue' : 'Decline'));
            await _frames(tester);

            expect(find.byType(VideoConfigDialog), findsOneWidget);
            expect(find.text(notice), findsOneWidget);
            expect(button(tester, 'Create video').onPressed, isNull);
            expect(find.text('Low-resolution preview'),
                accept ? findsOneWidget : findsNothing);
          });
        }
      }
    });

    testWidgets(
        'no video left on an encrypted trip: no clip counts before consent, '
        "the real ones once a preview's consent is accepted (F2-1)",
        (tester) async {
      final none = _plan(quota: _quotaNone);
      await openPreview(tester, (req) async {
        if (req.url.path.endsWith('/plan')) {
          return _json(
              200,
              hasGeometry(req)
                  ? none
                  : {
                      ...none,
                      'legs': 0,
                      'clip_counts': {'10': 0, '30': 0, '60': 0, '90': 0},
                      'days': 0,
                      'real_time_lengths': _realTimeLengths(0),
                    });
        }
        return server(consentOn: '/video/preview')(req);
      });
      expect(find.textContaining("You've used all 1 video"), findsOneWidget);
      expect(find.text('60 s'), findsOneWidget);
      expect(find.textContaining('clip'), findsNothing,
          reason: 'not "0 clips": the counts are unknown without geometry');

      await tapPreview(tester);
      expect(find.byType(VideoConsentDialog), findsOneWidget);
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);

      expect(find.text('2 clips'), findsOneWidget);
      expect(find.text('4 clips'), findsNWidgets(2));
      expect(find.textContaining("You've used all 1 video"), findsOneWidget);
      expect(find.text('Low-resolution preview'), findsOneWidget);
      expect(body(sent.lastWhere(isPreviewCreate))['decrypted_geometry'],
          {'7': _track});
    });

    testWidgets("declining a preview's consent keeps the dialog open",
        (tester) async {
      await openPreview(tester, server(consentOn: '/video/preview'));
      await tapPreview(tester);
      await tester.tap(find.text('Decline'));
      await _frames(tester);
      expect(find.byType(VideoConfigDialog), findsOneWidget);
      expect(find.text('Preview'), findsOneWidget);
      expect(sent.where(hasGeometry), isEmpty);
    });
  });

  group('length options (VIDEO_LENGTH_OPTIONS_PLAN U6)', () {
    final png = base64Decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0l'
        'EQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=');
    const selection = (
      days: {'2026-07-04', '2026-07-01', '2026-07-02'},
      activityIds: {7},
    );

    Map<String, dynamic> body(http.Request r) =>
        jsonDecode(r.body) as Map<String, dynamic>;

    /// A plan with a [days]-day axis; at 1 s a day the real-time video is
    /// 47 s, at 0.5 s the 10 s minimum, at 1.5 s over the maximum.
    Map<String, dynamic> plan(
            {int days = 6, Map<String, double?> lengths = const {}}) =>
        {
          ..._plan(),
          'clip_counts': {'10': 1, '30': 2, '60': 4, '90': 4},
          'days': days,
          'real_time_lengths': {
            '0.5': 10.0,
            '1.0': 47.0,
            '1.5': null,
            ...lengths,
          },
        };

    /// [p] for the plan, preview 9 done at once, video 60.
    Future<http.Response> Function(http.Request) server(
            [Map<String, dynamic>? p]) =>
        (req) async {
          final path = req.url.path;
          if (path.endsWith('/plan')) return _json(200, p ?? plan());
          if (path.endsWith('/video/preview')) return _json(201, {'job_id': 9});
          if (path.endsWith('/video/preview/9/bytes')) {
            return http.Response.bytes(png, 200,
                headers: {'content-type': 'image/webp'});
          }
          if (path.endsWith('/video/preview/9')) {
            return _json(200, {'status': 'done'});
          }
          return _json(201, {'job_id': 60});
        };

    Future<void> openWith(WidgetTester tester,
        Future<http.Response> Function(http.Request) h,
        {VideoSelection? selection,
        ThemeData? theme,
        TrackFetcher? fetchTrack}) async {
      var t = DateTime.utc(2026, 12, 4);
      await open(tester, h,
          selection: selection,
          theme: theme,
          fetchTrack: fetchTrack,
          now: () => t,
          wait: (d) {
            t = t.add(d);
            return Future<void>.delayed(const Duration(milliseconds: 50));
          });
    }

    Future<void> tap(WidgetTester tester, Finder f) async {
      await tester.ensureVisible(f);
      await tester.tap(f);
      await _frames(tester);
    }

    ButtonStyleButton button(WidgetTester tester, String label) =>
        tester.widget<ButtonStyleButton>(find.ancestor(
            of: find.text(label),
            matching: find.byWidgetPredicate((w) => w is ButtonStyleButton)));

    SegmentedButton<int> lengths(WidgetTester tester) => tester
        .widget<SegmentedButton<int>>(find.byType(SegmentedButton<int>).first);

    testWidgets('10 s is offered with its clip count and sent', (tester) async {
      await openWith(tester, server());
      expect(find.text('10 s'), findsOneWidget);
      expect(find.text('1 clip'), findsOneWidget);
      await tap(tester, find.text('10 s'));
      await tap(tester, find.widgetWithText(FilledButton, 'Create video'));
      expect(body(sent.last)['length_s'], 10);
      expect(body(sent.last).containsKey('days'), isFalse);
      expect(body(sent.last).containsKey('pacing'), isFalse);
    });

    testWidgets('"Selection only" is disabled with nothing selected',
        (tester) async {
      await openWith(tester, server());
      final scope = tester
          .widget<SegmentedButton<bool>>(find.byType(SegmentedButton<bool>));
      expect(scope.segments.last.enabled, isFalse);
      await tap(tester, find.text('Selection only'));
      expect(sent, hasLength(1), reason: 'no new plan');
    });

    testWidgets('"Selection only" shows the day count, re-plans and sends '
        'the days', (tester) async {
      await openWith(tester, server(), selection: selection);
      expect(find.text('3 days'), findsOneWidget);
      await tap(tester, find.text('Selection only'));
      expect(sent, hasLength(2));
      const sorted = ['2026-07-01', '2026-07-02', '2026-07-04'];
      expect(body(sent.last)['days'], sorted);

      await tap(tester, find.widgetWithText(FilledButton, 'Create video'));
      expect(sent.last.url.path, '/api/projects/Trip/video');
      expect(body(sent.last)['days'], sorted);
      expect(startedJob, 60);
    });

    testWidgets('a selection with nothing to animate can go back to the '
        'full trip', (tester) async {
      await openWith(tester, (req) async {
        if (body(req).containsKey('days')) {
          return _json(422, {'detail': 'Nothing in the selected days can be '
              'animated'});
        }
        return _json(200, plan());
      }, selection: selection);
      await tap(tester, find.text('Selection only'));
      expect(find.text('Nothing in the selected days can be animated'),
          findsOneWidget);
      await tap(tester, find.text('Full trip'));
      expect(body(sent.last).containsKey('days'), isFalse);
      expect(find.widgetWithText(FilledButton, 'Create video'), findsOneWidget);
      expect(button(tester, 'Create video').onPressed, isNotNull);
    });

    testWidgets('real-time: length line for a normal, minimum and too-long '
        'value; lengths greyed; sent with the pace', (tester) async {
      await openWith(tester, server());
      expect(lengths(tester).onSelectionChanged, isNotNull);

      await tap(tester, find.text('Real-time'));
      expect(find.text('1 s per day'), findsOneWidget);
      expect(find.text('Video length: 47 s'), findsOneWidget);
      expect(lengths(tester).onSelectionChanged, isNull);
      expect(sent, hasLength(1), reason: 'the plan answers both pacings');

      await tap(tester, find.byTooltip('Fewer seconds per day'));
      expect(find.text('0.5 s per day'), findsOneWidget);
      expect(find.text('Video length: 10 s (minimum)'), findsOneWidget);
      final fewer = tester.widget<IconButton>(find.ancestor(
          of: find.byIcon(Icons.remove), matching: find.byType(IconButton)));
      expect(fewer.onPressed, isNull, reason: '0.5 s is the smallest step');

      await tap(tester, find.byTooltip('More seconds per day'));
      await tap(tester, find.byTooltip('More seconds per day'));
      expect(find.text('1.5 s per day'), findsOneWidget);
      expect(find.text('Too long — max 180 s'), findsOneWidget);
      expect(button(tester, 'Create video').onPressed, isNull);
      expect(button(tester, 'Preview').onPressed, isNull);

      await tap(tester, find.byTooltip('Fewer seconds per day'));
      await tap(tester, find.widgetWithText(FilledButton, 'Create video'));
      expect(body(sent.last)['pacing'], 'per_day');
      expect(body(sent.last)['seconds_per_day'], 1.0);
    });

    testWidgets('real-time is disabled on an undated trip', (tester) async {
      await openWith(tester, server(plan(days: 0)));
      final box = tester.widget<CheckboxListTile>(find.byType(CheckboxListTile));
      expect(box.onChanged, isNull);
      expect(find.text('Needs dates, and nothing here is dated.'),
          findsOneWidget);
    });

    testWidgets('the preview says it shows the first 90 s of a longer video',
        (tester) async {
      await openWith(tester, server(plan(lengths: {'1.0': 120.0})));
      await tap(tester, find.text('90 s'));
      expect(find.text('Preview shows the first 90 s'), findsNothing);
      await tap(tester, find.text('Real-time'));
      expect(find.text('Preview shows the first 90 s'), findsOneWidget);
    });

    testWidgets('the preview goes out of date on real-time, its pace and '
        'the scope', (tester) async {
      await openWith(tester, server(), selection: selection);
      await tap(tester, find.text('Preview'));
      expect(find.text('Low-resolution preview'), findsOneWidget);
      const stale = 'Preview is for the previous settings';

      await tap(tester, find.text('Real-time'));
      expect(find.text(stale), findsOneWidget);
      await tap(tester, find.text('Real-time'));
      expect(find.text(stale), findsNothing);

      await tap(tester, find.text('Real-time'));
      await tap(tester, find.text('Preview'));
      expect(find.text(stale), findsNothing);
      await tap(tester, find.byTooltip('Fewer seconds per day'));
      expect(find.text(stale), findsOneWidget);
      await tap(tester, find.byTooltip('More seconds per day'));
      expect(find.text(stale), findsNothing);

      await tap(tester, find.text('Selection only'));
      expect(find.text(stale), findsOneWidget);
      await tap(tester, find.text('Full trip'));
      expect(find.text(stale), findsNothing);
    });

    const undated = 'Needs dates, and nothing here is dated.';
    const notDecrypted = "Available once this trip's tracks are decrypted: "
        'make a preview first.';

    CheckboxListTile realTimeBox(WidgetTester tester) =>
        tester.widget<CheckboxListTile>(find.byType(CheckboxListTile));

    testWidgets('real-time on an encrypted trip planned without its tracks '
        'says to make a preview first, then is offered (review U6R1-1)',
        (tester) async {
      // No video left: the server plans without asking consent, so it knows
      // no leg and no day; the preview's consent brings the real plan.
      final full = {...plan(), 'quota': _quotaNone};
      await openWith(tester, (req) async {
        final path = req.url.path;
        if (req.method == 'POST' && !hasGeometry(req)) {
          if (path.endsWith('/plan')) {
            return _json(200, {
              ...full,
              'legs': 0,
              'days': 0,
              'clip_counts': {'10': 0, '30': 0, '60': 0, '90': 0},
              'real_time_lengths': {'1.0': null},
            });
          }
          if (path.endsWith('/video/preview')) {
            return _json(409, {
              'detail': {
                ...(_consent409['detail'] as Map),
                'quota': _quotaNone,
                'available': true,
              }
            });
          }
        }
        if (path.endsWith('/plan')) return _json(200, full);
        return server()(req);
      });
      expect(realTimeBox(tester).onChanged, isNull);
      expect(find.text(notDecrypted), findsOneWidget);
      expect(find.text(undated), findsNothing);

      await tap(tester, find.text('Preview'));
      expect(find.byType(VideoConsentDialog), findsOneWidget);
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);
      expect(realTimeBox(tester).onChanged, isNotNull);
      expect(find.text('Every day gets the same time.'), findsOneWidget);
    });

    testWidgets('a dated plan without days still says nothing is dated '
        '(review U6R1-1)', (tester) async {
      await openWith(tester, server(plan(days: 0)));
      expect(find.text(undated), findsOneWidget);
      expect(find.text(notDecrypted), findsNothing);
    });

    testWidgets('declining the consent of a switch to the full trip keeps '
        'the selection and its preview (review U6R1-2)', (tester) async {
      // Rendering is down, so the plan asks no consent; the selection's
      // preview asks for activity 7. Rendering then comes back, and the
      // full trip's plan asks for 8 as well.
      var available = false;
      await openWith(tester, (req) async {
        final path = req.url.path;
        if (req.method == 'POST' &&
            (available || path.endsWith('/video/preview'))) {
          final b = body(req);
          final scope = b['days'] == null ? ['7', '8'] : ['7'];
          final have = ((b['decrypted_geometry'] as Map?) ?? const {}).keys;
          final missing = [
            for (final id in scope)
              if (!have.contains(id)) int.parse(id),
          ];
          if (missing.isNotEmpty) {
            return _json(409, {
              'detail': {
                ...(_consent409['detail'] as Map),
                'consent_required': missing,
                'quota': _quotaOne,
                'available': true,
              }
            });
          }
        }
        if (path.endsWith('/plan')) {
          return _json(200, {...plan(), 'available': available});
        }
        return server()(req);
      }, selection: selection);
      await tap(tester, find.text('Selection only'));
      await tap(tester, find.text('Preview'));
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);
      expect(find.text('Low-resolution preview'), findsOneWidget);

      available = true;
      await tap(tester, find.text('Full trip'));
      expect(find.byType(VideoConsentDialog), findsOneWidget);
      await tester.tap(find.text('Decline'));
      await _frames(tester);

      expect(find.byType(VideoConfigDialog), findsOneWidget);
      final scope = tester
          .widget<SegmentedButton<bool>>(find.byType(SegmentedButton<bool>));
      expect(scope.selected, {true});
      expect(find.text('Low-resolution preview'), findsOneWidget);
      for (final r
          in sent.where((r) => r.method == 'POST' && hasGeometry(r))) {
        expect((body(r)['decrypted_geometry'] as Map).keys, ['7']);
      }
    });

    /// An encrypted trip: activity 7 on the selected days, 8 outside them.
    /// A POST without geometry for every encrypted activity in its scope is
    /// a 409 listing the missing ones, as the server's `_consent` does (D9).
    Future<http.Response> Function(http.Request) encrypted() => (req) async {
          if (req.method == 'POST') {
            final b = body(req);
            final scope = b['days'] == null ? ['7', '8'] : ['7'];
            final have = ((b['decrypted_geometry'] as Map?) ?? const {}).keys;
            final missing = [
              for (final id in scope)
                if (!have.contains(id)) int.parse(id),
            ];
            if (missing.isNotEmpty) {
              return _json(409, {
                'detail': {
                  ...(_consent409['detail'] as Map),
                  'consent_required': missing,
                  'quota': _quotaOne,
                  'available': true,
                }
              });
            }
          }
          return server()(req);
        };

    /// Activity 8's stored track, which this device can't decrypt.
    Future<Map<String, dynamic>?> locked8(int id) async => {
          'id': id,
          'map': {'summary_polyline': 'v1.locked.cipher'},
        };

    Future<void> createSelection(WidgetTester tester) async {
      await tap(tester, find.text('Selection only'));
      expect(find.byType(VideoConsentDialog), findsOneWidget);
      expect(find.textContaining('its encrypted activity'), findsOneWidget);
      expect(body(sent.last)['days'],
          ['2026-07-01', '2026-07-02', '2026-07-04']);
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);
      await tap(tester, find.widgetWithText(FilledButton, 'Create video'));
      expect(startedJob, 60);
      final create = body(sent.last);
      expect(sent.last.url.path, '/api/projects/Trip/video');
      expect((create['decrypted_geometry'] as Map).keys, ['7']);
      expect(create['days'], ['2026-07-01', '2026-07-02', '2026-07-04']);
    }

    testWidgets("declining the full trip's consent keeps the dialog open on "
        "the scope, and the selection asks only for its days' tracks "
        '(review I1-1)', (tester) async {
      await openWith(tester, encrypted(), selection: selection);
      expect(find.byType(VideoConsentDialog), findsOneWidget);
      await tester.tap(find.text('Decline'));
      await _frames(tester);

      expect(find.byType(VideoConfigDialog), findsOneWidget);
      expect(find.textContaining("tracks weren't decrypted"), findsOneWidget);
      expect(button(tester, 'Create video').onPressed, isNull);
      expect(sent, hasLength(1));
      expect(hasGeometry(sent.single), isFalse);

      await createSelection(tester);
    });

    testWidgets("a track outside the selection this device can't decrypt "
        'still lets the selection be made (review I1-1)', (tester) async {
      await openWith(tester, encrypted(),
          selection: selection, fetchTrack: locked8);
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);
      expect(find.textContaining("can't be decrypted on this device"),
          findsOneWidget);
      expect(sent.where(hasGeometry), isEmpty);

      await createSelection(tester);
    });

    testWidgets('an older server: no 10 s, "Selection only" and real-time '
        'off, and nothing new sent (review U6R1-4)', (tester) async {
      await openWith(tester, server(_plan(olderServer: true)),
          selection: selection);
      expect(find.text('10 s'), findsNothing);
      expect(find.text('30 s'), findsOneWidget);
      final scope = tester
          .widget<SegmentedButton<bool>>(find.byType(SegmentedButton<bool>));
      expect(scope.segments.last.enabled, isFalse);
      expect(find.text('Selection only needs a newer server.'), findsOneWidget);
      expect(realTimeBox(tester).onChanged, isNull);
      expect(find.text('Needs a newer server.'), findsOneWidget);

      await tap(tester, find.text('Selection only'));
      await tap(tester, find.text('Real-time'));
      await tap(tester, find.text('Preview'));
      await tap(tester, find.widgetWithText(FilledButton, 'Create video'));
      expect(startedJob, 60);
      final posts = sent.where((r) => r.method == 'POST').toList();
      expect(posts, hasLength(3), reason: 'plan, preview and video');
      for (final r in posts) {
        for (final k in ['pacing', 'seconds_per_day', 'days']) {
          expect(body(r).containsKey(k), isFalse, reason: '${r.url} $k');
        }
      }
    });

    group('on a 360 dp phone', () {
      setUpAll(loadRealFonts);

      testWidgets('scope, lengths and the real-time stepper fit',
          (tester) async {
        tester.view.physicalSize = const Size(360, 640);
        tester.view.devicePixelRatio = 1.0;
        addTearDown(tester.view.resetPhysicalSize);
        addTearDown(tester.view.resetDevicePixelRatio);

        await openWith(tester, server(), selection: selection,
            theme: ThemeData(fontFamily: kFontFamily));
        await tap(tester, find.text('Real-time'));
        await tap(tester, find.byTooltip('More seconds per day'));
        expect(tester.takeException(), isNull);

        final dialog = tester.getRect(find.byType(AlertDialog));
        for (final f in [
          find.byType(SegmentedButton<bool>),
          find.byType(SegmentedButton<int>).first,
          find.text('Too long — max 180 s'),
          find.byTooltip('More seconds per day'),
        ]) {
          await tester.ensureVisible(f);
          await _frames(tester);
          final r = tester.getRect(f);
          expect(r.left, greaterThanOrEqualTo(dialog.left), reason: '$f');
          expect(r.right, lessThanOrEqualTo(dialog.right), reason: '$f');
        }
        for (final label in ['Selection only', '10 s', '1 clip', '3 days']) {
          final paragraph =
              tester.renderObject<RenderParagraph>(find.text(label));
          expect(paragraph.didExceedMaxLines, isFalse, reason: label);
          final singleLine = TextPainter(
            text: TextSpan(text: label, style: paragraph.text.style),
            textDirection: TextDirection.ltr,
            textScaler: paragraph.textScaler,
          )..layout();
          expect(paragraph.size.height,
              moreOrLessEquals(singleLine.height, epsilon: 0.5),
              reason: '"$label" wrapped onto more than one line');
        }
      });
    });
  });

  group('overview framing (VIDEO_OVERVIEW_FRAMING_PLAN U4)', () {
    const selection = (days: {'2026-07-01'}, activityIds: {7});
    const faded = 'Show the rest of the trip, faded';

    Map<String, dynamic> body(http.Request r) =>
        jsonDecode(r.body) as Map<String, dynamic>;

    Set<String> geometryOf(http.Request r) =>
        ((body(r)['decrypted_geometry'] as Map?) ?? const {})
            .keys
            .cast<String>()
            .toSet();

    /// Activity 8, outside the selection, with a plaintext track once
    /// "decrypted" (the dialog's reveal is the identity).
    Future<Map<String, dynamic>?> fetch8(int id) async => {
          'id': id,
          'map': {
            'summary_polyline': encodePolyline([(38.7, -9.1), (41.1, -8.6)]),
          },
        };

    /// A plan of a current server, or without `overview_options` when
    /// [older]; preview 9 done at once, video 70. When [encrypted], 7 and 8
    /// are encrypted and a POST is checked as the server's `_consent` does
    /// (D5, D6).
    Future<http.Response> Function(http.Request) server(
            {bool older = false, bool encrypted = false}) =>
        (req) async {
          final path = req.url.path;
          if (req.method == 'POST' && encrypted) {
            final b = body(req);
            final isFaded = b['overview_context'] == 'faded';
            final scope = b['days'] == null || isFaded ? ['7', '8'] : ['7'];
            final have = geometryOf(req);
            final missing = [
              for (final id in scope)
                if (!have.contains(id)) int.parse(id),
            ];
            final bounds = b['days'] != null &&
                    !isFaded &&
                    b['overview_framing'] == 'trip' &&
                    b['trip_bounds'] == null
                ? [8]
                : <int>[];
            if (missing.isNotEmpty || bounds.isNotEmpty) {
              return _json(409, {
                'detail': {
                  ...(_consent409['detail'] as Map),
                  'consent_required': missing,
                  'bounds_required': bounds,
                  'quota': _quotaOne,
                  'available': true,
                }
              });
            }
          }
          if (path.endsWith('/plan')) {
            return _json(200, {
              ..._plan(),
              if (!older) 'overview_options': true,
            });
          }
          if (path.endsWith('/video/preview')) return _json(201, {'job_id': 9});
          return _json(201, {'job_id': 70});
        };

    Future<void> tap(WidgetTester tester, Finder f) async {
      await tester.ensureVisible(f);
      await tester.tap(f);
      await _frames(tester);
    }

    Future<void> overviewOnSelection(WidgetTester tester) async {
      await tap(tester, find.text('Overview'));
      await tap(tester, find.text('Selection only'));
    }

    /// Declines the full trip's consent, accepts the selection's (7), then
    /// picks Overview.
    Future<void> consentToSelection(WidgetTester tester) async {
      await tester.tap(find.text('Decline'));
      await _frames(tester);
      await tap(tester, find.text('Selection only'));
      expect(find.text('Send decrypted tracks?'), findsOneWidget);
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);
      await tap(tester, find.text('Overview'));
      expect(find.text('Frame'), findsOneWidget);
    }

    testWidgets('shown only with Overview and Selection only; sent when '
        'chosen', (tester) async {
      await open(tester, server(), selection: selection);
      expect(find.text('Frame'), findsNothing);
      await tap(tester, find.text('Overview'));
      expect(find.text('Frame'), findsNothing, reason: 'full trip');
      await tap(tester, find.text('Selection only'));
      expect(find.text('Frame'), findsOneWidget);
      expect(find.text('Whole trip'), findsOneWidget);
      expect(find.text(faded), findsOneWidget);

      await tap(tester, find.text('Whole trip'));
      expect(body(sent.last)['overview_framing'], 'trip');
      expect(sent.last.url.path, endsWith('/plan'));
      await tap(tester, find.text(faded));
      expect(body(sent.last)['overview_context'], 'faded');

      await tap(tester, find.text('Follow'));
      expect(find.text('Frame'), findsNothing);
      await tap(tester, find.text('Overview'));
      expect(tester.widget<SwitchListTile>(find.byType(SwitchListTile)).value,
          isTrue,
          reason: 'kept while hidden');

      await tap(tester, find.widgetWithText(FilledButton, 'Create video'));
      expect(startedJob, 70);
      final create = body(sent.last);
      expect(create['overview_framing'], 'trip');
      expect(create['overview_context'], 'faded');
    });

    testWidgets("an older server's plan hides the options", (tester) async {
      await open(tester, server(older: true), selection: selection);
      await overviewOnSelection(tester);
      expect(find.text('Frame'), findsNothing);
      expect(find.text('Whole trip'), findsNothing);
      expect(find.text(faded), findsNothing);
    });

    testWidgets('an encrypted trip asks for its extent, then sends the box '
        'and says so', (tester) async {
      await open(tester, server(encrypted: true),
          selection: selection, fetchTrack: fetch8);
      await consentToSelection(tester);

      await tap(tester, find.text('Whole trip'));
      expect(find.text("Send your trip's extent?"), findsOneWidget);
      expect(find.textContaining('sends only the rectangle'), findsOneWidget);
      await tester.tap(find.text('Send and continue'));
      await _frames(tester);

      expect(find.byType(VideoConsentDialog), findsNothing);
      expect(body(sent.last)['trip_bounds'], isA<Map>());
      expect(geometryOf(sent.last), {'7'});
      expect(find.text("Includes your trip's extent, deleted after the "
          'render.'), findsOneWidget);
    });

    testWidgets('declining the extent puts the framing back', (tester) async {
      await open(tester, server(encrypted: true),
          selection: selection, fetchTrack: fetch8);
      await consentToSelection(tester);

      await tap(tester, find.text('Whole trip'));
      await tester.tap(find.text('Decline'));
      await _frames(tester);
      expect(find.byType(VideoConfigDialog), findsOneWidget);
      final frame = tester.widget<SegmentedButton<String>>(
          find.byType(SegmentedButton<String>));
      expect(frame.selected, {'selection'});
      expect(sent.where((r) => body(r).containsKey('trip_bounds')), isEmpty);
    });

    group('consent wordings (D10)', () {
      Future<void> show(WidgetTester tester, int tracks, int bounds) =>
          tester.pumpWidget(MaterialApp(
              home: VideoConsentDialog(
                  activityCount: tracks, boundsCount: bounds)));

      testWidgets('tracks only: as before', (tester) async {
        await show(tester, 2, 0);
        expect(find.text('Send decrypted tracks?'), findsOneWidget);
        expect(find.textContaining('its 2 encrypted activities'),
            findsOneWidget);
        expect(find.textContaining('rectangle'), findsNothing);
        expect(
            find.textContaining('They are used only to render this video '
                'and are deleted as soon as it finishes or fails.'),
            findsOneWidget);
      });

      testWidgets('extent only: only the rectangle, never the tracks',
          (tester) async {
        await show(tester, 0, 3);
        expect(find.text("Send your trip's extent?"), findsOneWidget);
        expect(find.textContaining("can’t draw"), findsNothing);
        expect(
            find.textContaining('decrypts the 3 encrypted activities outside '
                'the selection and sends only the rectangle that contains '
                'them, never their tracks.'),
            findsOneWidget);
        expect(
            find.textContaining('The rectangle is used only to render this '
                'video and is deleted as soon as it finishes or fails.'),
            findsOneWidget);
      });

      testWidgets('both: the two sentences together', (tester) async {
        await show(tester, 1, 1);
        expect(find.text('Send decrypted tracks?'), findsOneWidget);
        expect(find.textContaining('its encrypted activity. To include them'),
            findsOneWidget);
        expect(
            find.textContaining('it also decrypts the encrypted activity '
                'outside the selection and sends only the rectangle'),
            findsOneWidget);
      });
    });

    group('on a 360 dp phone', () {
      setUpAll(loadRealFonts);

      testWidgets('both controls fit; the choices stay on one line',
          (tester) async {
        tester.view.physicalSize = const Size(360, 640);
        tester.view.devicePixelRatio = 1.0;
        addTearDown(tester.view.resetPhysicalSize);
        addTearDown(tester.view.resetDevicePixelRatio);

        await open(tester, server(),
            selection: selection, theme: ThemeData(fontFamily: kFontFamily));
        await overviewOnSelection(tester);
        await tap(tester, find.text('Whole trip'));
        await tap(tester, find.text(faded));
        expect(tester.takeException(), isNull);

        final dialog = tester.getRect(find.byType(AlertDialog));
        for (final f in [
          find.byType(SegmentedButton<String>),
          find.byType(SwitchListTile),
          find.text(faded),
        ]) {
          await tester.ensureVisible(f);
          await _frames(tester);
          final r = tester.getRect(f);
          expect(r.left, greaterThanOrEqualTo(dialog.left), reason: '$f');
          expect(r.right, lessThanOrEqualTo(dialog.right), reason: '$f');
        }
        // The switch's title may wrap, as a list tile's does.
        for (final label in ['Selection', 'Whole trip']) {
          final paragraph =
              tester.renderObject<RenderParagraph>(find.text(label));
          expect(paragraph.didExceedMaxLines, isFalse, reason: label);
          final singleLine = TextPainter(
            text: TextSpan(text: label, style: paragraph.text.style),
            textDirection: TextDirection.ltr,
            textScaler: paragraph.textScaler,
          )..layout();
          expect(paragraph.size.height,
              moreOrLessEquals(singleLine.height, epsilon: 0.5),
              reason: '"$label" wrapped onto more than one line');
        }
      });
    });
  });

  group('format (MOBILE_VIDEO_FORMAT_PLAN U4)', () {
    final png = base64Decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0l'
        'EQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=');
    const stale = 'Preview is for the previous settings';

    Map<String, dynamic> body(http.Request r) =>
        jsonDecode(r.body) as Map<String, dynamic>;

    bool isCreate(http.Request r) => r.url.path == '/api/projects/Trip/video';
    bool isPreviewCreate(http.Request r) =>
        r.url.path == '/api/projects/Trip/video/preview';

    /// A plan listing both formats, or none when [older]; preview 9 done at
    /// once, video 60.
    Future<http.Response> Function(http.Request) server({bool older = false}) =>
        (req) async {
          final path = req.url.path;
          if (path.endsWith('/plan')) {
            return _json(200,
                _plan(formats: older ? null : const ['wide', 'mobile']));
          }
          if (path.endsWith('/video/preview')) return _json(201, {'job_id': 9});
          if (path.endsWith('/video/preview/9/bytes')) {
            return http.Response.bytes(png, 200,
                headers: {'content-type': 'image/webp'});
          }
          if (path.endsWith('/video/preview/9')) {
            return _json(200, {'status': 'done'});
          }
          return _json(201, {'job_id': 60});
        };

    Future<void> openFormat(WidgetTester tester, {bool older = false}) =>
        open(tester, server(older: older),
            wait: (_) => Future<void>.delayed(const Duration(milliseconds: 50)));

    Future<void> tapText(WidgetTester tester, String text) async {
      await tester.ensureVisible(find.text(text));
      await tester.tap(find.text(text));
      await _frames(tester);
    }

    Future<void> create(WidgetTester tester) async {
      final f = find.widgetWithText(FilledButton, 'Create video');
      await tester.ensureVisible(f);
      await tester.tap(f);
      await _frames(tester);
    }

    Rect previewBox(WidgetTester tester) => tester.getRect(find.ancestor(
        of: find.byType(VideoPreviewImage),
        matching: find.byType(AspectRatio)));

    SegmentedButton<String> formatControl(WidgetTester tester) =>
        tester.widget<SegmentedButton<String>>(
            find.byType(SegmentedButton<String>));

    testWidgets('Wide by default, and sent', (tester) async {
      await openFormat(tester);
      expect(find.text('Format'), findsOneWidget);
      expect(formatControl(tester).selected, {'wide'});
      await create(tester);
      expect(startedJob, 60);
      expect(body(sent.singleWhere(isCreate))['format'], 'wide');
    });

    testWidgets('choosing Mobile sends mobile', (tester) async {
      await openFormat(tester);
      await tapText(tester, 'Mobile');
      expect(formatControl(tester).selected, {'mobile'});
      await create(tester);
      expect(body(sent.singleWhere(isCreate))['format'], 'mobile');
      expect(body(sent.singleWhere(isCreate))['height'], 720);
    });

    testWidgets('a plan without formats shows no Format and sends none',
        (tester) async {
      await openFormat(tester, older: true);
      expect(find.text('Format'), findsNothing);
      expect(find.text('Mobile'), findsNothing);
      expect(find.byType(SegmentedButton<String>), findsNothing);
      await tapText(tester, 'Preview');
      await create(tester);
      expect(startedJob, 60);
      for (final r in sent.where((r) => r.method == 'POST')) {
        expect(body(r).containsKey('format'), isFalse, reason: '${r.url}');
      }
    });

    testWidgets('a Wide preview keeps its 16:9 box while dimmed after '
        'switching to Mobile; changing back makes it current', (tester) async {
      await openFormat(tester);
      await tapText(tester, 'Preview');
      expect(body(sent.singleWhere(isPreviewCreate))['format'], 'wide');
      final wide = previewBox(tester);
      expect(wide.height, moreOrLessEquals(wide.width * 9 / 16, epsilon: 0.5));

      await tapText(tester, 'Mobile');
      expect(find.text(stale), findsOneWidget);
      expect(
          tester
              .widget<VideoPreviewImage>(find.byType(VideoPreviewImage))
              .dimmed,
          isTrue);
      expect(previewBox(tester).size, wide.size);

      await tapText(tester, 'Wide');
      expect(find.text(stale), findsNothing);
    });

    testWidgets('a Mobile preview is in a centred 9:16 box at most 360 px '
        'tall', (tester) async {
      await openFormat(tester);
      await tapText(tester, 'Mobile');
      await tapText(tester, 'Preview');
      expect(body(sent.singleWhere(isPreviewCreate))['format'], 'mobile');
      expect(find.text('Low-resolution preview'), findsOneWidget);

      final box = previewBox(tester);
      expect(box.height, lessThanOrEqualTo(360));
      expect(box.height, greaterThan(300));
      expect(box.width, moreOrLessEquals(box.height * 9 / 16, epsilon: 0.5));
      final column = tester.getRect(find.ancestor(
          of: find.text('Low-resolution preview'),
          matching: find.byType(Column)).first);
      expect(box.center.dx, moreOrLessEquals(column.center.dx, epsilon: 0.5));
    });

    group('on a 360 dp phone', () {
      setUpAll(loadRealFonts);

      testWidgets('the control fits; the choices stay on one line',
          (tester) async {
        tester.view.physicalSize = const Size(360, 640);
        tester.view.devicePixelRatio = 1.0;
        addTearDown(tester.view.resetPhysicalSize);
        addTearDown(tester.view.resetDevicePixelRatio);

        await open(tester, server(),
            theme: ThemeData(fontFamily: kFontFamily),
            wait: (_) =>
                Future<void>.delayed(const Duration(milliseconds: 50)));
        await tapText(tester, 'Mobile');
        await tapText(tester, 'Preview');
        expect(tester.takeException(), isNull);

        final dialog = tester.getRect(find.byType(AlertDialog));
        for (final f in [
          find.byType(SegmentedButton<String>),
          find.byType(VideoPreviewImage),
        ]) {
          await tester.ensureVisible(f);
          await _frames(tester);
          final r = tester.getRect(f);
          expect(r.left, greaterThanOrEqualTo(dialog.left), reason: '$f');
          expect(r.right, lessThanOrEqualTo(dialog.right), reason: '$f');
        }
        expect(previewBox(tester).height, lessThanOrEqualTo(360));
        for (final label in ['Wide', 'Mobile']) {
          final paragraph =
              tester.renderObject<RenderParagraph>(find.text(label));
          final singleLine = TextPainter(
            text: TextSpan(text: label, style: paragraph.text.style),
            textDirection: TextDirection.ltr,
            textScaler: paragraph.textScaler,
          )..layout();
          expect(paragraph.size.height,
              moreOrLessEquals(singleLine.height, epsilon: 0.5),
              reason: '"$label" wrapped onto more than one line');
        }
      });
    });
  });
}
