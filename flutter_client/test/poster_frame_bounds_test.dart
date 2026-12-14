// Pure-function tests (mirrors photo_match_test.dart's style — no widget
// pump needed) for the frame-picker's screen-rect layout and the
// MapCamera -> poster-API-bounds conversion (issue #14, unit F; #749).

import 'dart:math' as math;

import 'package:material_ui/material_ui.dart' show Size;
import 'package:flutter_map/flutter_map.dart' show Epsg3857, MapCamera;
import 'package:flutter_test/flutter_test.dart';
import 'package:latlong2/latlong.dart' show LatLng;
import 'package:traxjourney_client/src/projects/map_panel.dart';

void main() {
  group('frameRectFor', () {
    test('landscape frame is wider than tall', () {
      final rect = frameRectFor(const Size(800, 600), 'landscape');
      expect(rect.width, greaterThan(rect.height));
    });

    test('portrait frame is taller than wide', () {
      final rect = frameRectFor(const Size(800, 600), 'portrait');
      expect(rect.height, greaterThan(rect.width));
    });

    test('landscape frame matches the A0 aspect ratio (1189:841)', () {
      final rect = frameRectFor(const Size(1000, 1000), 'landscape');
      expect(rect.width / rect.height, closeTo(1189 / 841, 0.001));
    });

    test('portrait frame matches the A0 aspect ratio (841:1189)', () {
      final rect = frameRectFor(const Size(1000, 1000), 'portrait');
      expect(rect.width / rect.height, closeTo(841 / 1189, 0.001));
    });

    test('frame is centered within the available size', () {
      const size = Size(800, 600);
      final rect = frameRectFor(size, 'landscape', padding: 20);
      expect(rect.left, closeTo(size.width / 2 - rect.width / 2, 0.001));
      expect(rect.top, closeTo(size.height / 2 - rect.height / 2, 0.001));
    });

    test('frame never exceeds the padded bounds on a narrow viewport', () {
      const size = Size(300, 900);
      final rect = frameRectFor(size, 'landscape', padding: 16);
      expect(rect.width, lessThanOrEqualTo(size.width - 32 + 0.001));
      expect(rect.height, lessThanOrEqualTo(size.height - 32 + 0.001));
    });
  });

  group('posterBoundsFromCamera', () {
    MapCamera cameraAt(LatLng center, double zoom,
            {Size size = const Size(800, 600)}) =>
        MapCamera(
          crs: const Epsg3857(),
          center: center,
          zoom: zoom,
          rotation: 0,
          nonRotatedSize: size,
        );

    // The zoom at which an 800 px wide map shows [degrees] of longitude.
    double zoomShowing(double degrees) =>
        math.log(800 * 360 / (degrees * 256)) / math.ln2;

    test('a camera centred on the date line gives a box past 180', () {
      final b = posterBoundsFromCamera(
          cameraAt(const LatLng(-17, 180), zoomShowing(20)));
      expect(b['west'], closeTo(170, 1e-6));
      expect(b['east'], closeTo(190, 1e-6));
    });

    test('visibleBounds clips that same frame at 180 (the #749 cause)', () {
      final camera = cameraAt(const LatLng(-17, 180), zoomShowing(20));
      expect(camera.visibleBounds.east, lessThanOrEqualTo(180));
      expect(camera.visibleBounds.west, greaterThanOrEqualTo(-180));
    });

    test('a camera west of the date line gives a box below -180', () {
      final b = posterBoundsFromCamera(
          cameraAt(const LatLng(-17, -180), zoomShowing(20)));
      expect(b['west'], closeTo(-190, 1e-6));
      expect(b['east'], closeTo(-170, 1e-6));
    });

    test('an ordinary camera gives the same box as visibleBounds', () {
      final camera = cameraAt(const LatLng(48, 2), 6);
      final b = posterBoundsFromCamera(camera);
      final v = camera.visibleBounds;
      expect(b['north'], v.north);
      expect(b['south'], v.south);
      expect(b['west'], closeTo(v.west, 1e-3));
      expect(b['east'], closeTo(v.east, 1e-3));
    });

    test('a camera zoomed out past one world gives a width of exactly 360',
        () {
      final b = posterBoundsFromCamera(
          cameraAt(const LatLng(10, -0.1), 0, size: const Size(1600, 900)));
      expect(b['east']! - b['west']!, 360.0);
      expect(b['west'], closeTo(-180.1, 1e-9));
    });
  });
}
