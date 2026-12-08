// The PNG export (#713): the strip along the bottom of the map area carries
// the map credit always and the app's mark unless a permitted account turned
// it off; the export dialog offers that choice only to such an account.

import 'dart:typed_data';
import 'dart:ui' as ui;

import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:traxjourney_client/src/billing/billing_service.dart';
import 'package:traxjourney_client/src/core/brand.dart';
import 'package:traxjourney_client/src/projects/image_export.dart';

const _w = 1200;
const _h = 900;

/// A uniform [colour] image of [_w] x [_h], standing in for a captured map.
Future<ui.Image> _blank(Color colour) {
  final recorder = ui.PictureRecorder();
  Canvas(recorder).drawRect(
    Rect.fromLTWH(0, 0, _w.toDouble(), _h.toDouble()),
    Paint()..color = colour,
  );
  return recorder.endRecording().toImage(_w, _h);
}

/// The RGBA bytes of [composeExportImage] drawn over a blank [colour] image.
Future<Uint8List> _compose({
  required bool showBrandMark,
  required double mapHeight,
  Color colour = const Color(0xFFFFFFFF),
}) async {
  final src = await _blank(colour);
  final picture = composeExportImage(
    src,
    showBrandMark: showBrandMark,
    mapHeight: mapHeight,
  );
  final out = await picture.toImage(_w, _h);
  final data = await out.toByteData();
  return data!.buffer.asUint8List();
}

/// Pixels in rows [top, bottom) and columns [left, right) differing from
/// the opaque [colour].
int _differing(
  Uint8List rgba, {
  required int top,
  required int bottom,
  int left = 0,
  int right = _w,
  Color colour = const Color(0xFFFFFFFF),
}) {
  final r = (colour.r * 255).round();
  final g = (colour.g * 255).round();
  final b = (colour.b * 255).round();
  var n = 0;
  for (var y = top; y < bottom; y++) {
    for (var x = left; x < right; x++) {
      final i = (y * _w + x) * 4;
      if (rgba[i] != r || rgba[i + 1] != g || rgba[i + 2] != b) n++;
    }
  }
  return n;
}

/// The strip's band sits in the last ~2 % of the map area's height at this
/// width; 40 rows is comfortably more than that and well short of the map.
const _strip = 40;

/// Answers `status()` with a plan that does or does not allow taking the
/// mark off; [removable] null leaves the field out, as an older server does.
class _Billing implements BillingService {
  final bool? removable;
  _Billing(this.removable);

  @override
  Future<BillingStatus> status() async => BillingStatus.fromJson({
        'billing_enabled': true,
        'brand_mark_removable': ?removable,
      });

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

/// Opens the dialog, optionally unticks the mark, exports; returns whether
/// the mark's checkbox was shown and the options handed to the export.
Future<(bool, ImageExportOptions?)> _openAndExport(
  WidgetTester tester, {
  required BillingService billing,
  bool untickMark = false,
}) async {
  ImageExportOptions? result;
  await tester.pumpWidget(MaterialApp(
    home: Scaffold(
      body: Builder(
        builder: (context) => ElevatedButton(
          onPressed: () => showDialog<void>(
            context: context,
            builder: (_) => ImageExportDialog(
              projectName: 'Trip',
              onExport: (o) => result = o,
              billing: billing,
            ),
          ),
          child: const Text('open'),
        ),
      ),
    ),
  ));
  await tester.tap(find.text('open'));
  await tester.pumpAndSettle();
  final shown = find.text('Show the $kAppName mark').evaluate().isNotEmpty;
  if (untickMark) {
    await tester.tap(find.text('Show the $kAppName mark'));
    await tester.pump();
  }
  await tester.tap(find.text('Export PNG'));
  await tester.pumpAndSettle();
  return (shown, result);
}

void main() {
  group('composeExportImage', () {
    testWidgets('the strip is drawn at the bottom of the map area, the mark '
        'at its left', (tester) async {
      await tester.runAsync(() async {
        final withMark =
            await _compose(showBrandMark: true, mapHeight: _h.toDouble());
        final without =
            await _compose(showBrandMark: false, mapHeight: _h.toDouble());

        // The credit at the right is printed either way.
        expect(
            _differing(without, top: _h - _strip, bottom: _h, left: _w ~/ 2),
            greaterThan(0));
        // The mark adds ink at the left.
        final leftWith =
            _differing(withMark, top: _h - _strip, bottom: _h, right: _w ~/ 2);
        final leftWithout =
            _differing(without, top: _h - _strip, bottom: _h, right: _w ~/ 2);
        expect(leftWith, greaterThan(leftWithout));
        expect(leftWith, greaterThan(0));
        // Nothing above the strip.
        expect(_differing(withMark, top: 0, bottom: _h - _strip), 0);
      });
    });

    testWidgets('a translucent band backs the strip', (tester) async {
      await tester.runAsync(() async {
        const grey = Color(0xFF808080);
        final rgba = await _compose(
            showBrandMark: false, mapHeight: _h.toDouble(), colour: grey);
        // The band lightens the bottom row of the map across its width.
        final i = ((_h - 1) * _w + 1) * 4;
        expect(rgba[i], greaterThan(0x80));
        expect(_differing(rgba, top: 0, bottom: _h - _strip, colour: grey), 0);
      });
    });

    testWidgets('with the chart below the map, its rows are untouched',
        (tester) async {
      await tester.runAsync(() async {
        const mapHeight = 700;
        final rgba = await _compose(
            showBrandMark: true, mapHeight: mapHeight.toDouble());

        expect(_differing(rgba, top: mapHeight, bottom: _h), 0);
        expect(
            _differing(rgba,
                top: mapHeight - _strip, bottom: mapHeight, right: _w ~/ 2),
            greaterThan(0));
      });
    });
  });

  group('ImageExportDialog', () {
    for (final removable in [false, null]) {
      testWidgets('no checkbox and the mark is forced when the flag is '
          '$removable', (tester) async {
        final (shown, opts) =
            await _openAndExport(tester, billing: _Billing(removable));
        expect(shown, isFalse);
        expect(opts!.showBrandMark, isTrue);
      });
    }

    testWidgets('a permitted account keeps the mark by default',
        (tester) async {
      final (shown, opts) =
          await _openAndExport(tester, billing: _Billing(true));
      expect(shown, isTrue);
      expect(opts!.showBrandMark, isTrue);
    });

    testWidgets('a permitted account can untick it', (tester) async {
      final (_, opts) = await _openAndExport(tester,
          billing: _Billing(true), untickMark: true);
      expect(opts!.showBrandMark, isFalse);
    });
  });
}
