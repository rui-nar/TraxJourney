// Tests the client side of the overview framing's wire contract
// (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md, U4): tripBoundsOf, the box an
// encrypted trip's whole-trip framing sends instead of tracks (D5) —
// unwrapped across ±180°, clamped to one world — and the plan's
// `overview_options` (D8) and the 409's `bounds_required` as the client
// reads them; and the plan of both scopes
// (docs/plans/VIDEO_PLAN_ONCE_PLAN.md, Convention 1): `both_scopes`,
// `selection` and its `error`.

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/api/video_api.dart';
import 'package:traxjourney_client/src/track_metrics/polyline_encoder.dart';

/// A polyline through [points], `(lat, lon)`.
String line(List<(double, double)> points) => encodePolyline(points);

void main() {
  group('tripBoundsOf', () {
    test('is the box of every point of every line', () {
      final b = tripBoundsOf([
        line([(48.85, 2.35), (48.86, 2.36)]),
        line([(38.72, -9.14), (41.15, -8.61)]),
      ])!;
      expect(b.west, closeTo(-9.14, 1e-9));
      expect(b.east, closeTo(2.36, 1e-9));
      expect(b.south, closeTo(38.72, 1e-9));
      expect(b.north, closeTo(48.86, 1e-9));
      expect(b.toJson().keys, ['west', 'south', 'east', 'north']);
    });

    test('is null without a point', () {
      expect(tripBoundsOf([]), isNull);
    });

    test('a line crossing ±180° gives a narrow box, not one round the world',
        () {
      // Fiji to Samoa, across the antimeridian.
      final b = tripBoundsOf([
        line([(-18.1, 178.4), (-17.0, -179.5)]),
        line([(-14.3, -172.0)]),
      ])!;
      expect(b.east - b.west, lessThan(180));
      expect(b.west, closeTo(178.4, 1e-9));
      expect(b.east, closeTo(188.0, 1e-9));
      expect(b.west, lessThanOrEqualTo(b.east));
    });

    test('a box wider than one world is clamped to east = west + 360', () {
      // Eastward round the world and on past the start: 400° unwrapped.
      final b = tripBoundsOf([
        line([(0, 0), (10, 100), (20, -160)]),
        line([(30, -60), (40, 40)]),
      ])!;
      expect(b.west, closeTo(0, 1e-9));
      expect(b.east, closeTo(360, 1e-9));
      expect(b.east - b.west, lessThanOrEqualTo(360));
      expect(b.south, closeTo(0, 1e-9));
      expect(b.north, closeTo(40, 1e-9));
    });
  });

  group('wire', () {
    Map<String, dynamic> plan([Map<String, dynamic> extra = const {}]) => {
          'available': true,
          'legs': 1,
          'clip_counts': {'60': 1},
          'days': 1,
          'real_time_lengths': {'1.0': 10.0},
          'skipped': [],
          'quota': {'limit': null, 'used': 0, 'remaining': null},
          'resolutions': [720],
          ...extra,
        };

    test("the plan's overview_options says the server takes the options",
        () {
      expect(VideoPlan.fromJson(plan({'overview_options': true}))
          .overviewOptions, isTrue);
      expect(VideoPlan.fromJson(plan()).overviewOptions, isFalse,
          reason: 'an older server');
    });

    test('both scopes (VIDEO_PLAN_ONCE_PLAN D1, D8): the top level is the '
        "full trip, `selection` the selection's figures", () {
      final p = VideoPlan.fromJson(plan({
        'both_scopes': true,
        'skipped': [{}],
        'selection': {
          'legs': 0,
          'clip_counts': {'60': 0},
          'days': 2,
          'real_time_lengths': {'1.0': 10.0},
          'skipped': [],
          'error': null,
        },
      }));
      expect(p.bothScopes, isTrue);
      expect(p.fullTrip.legs, 1);
      expect(p.fullTrip.clipCounts, {60: 1});
      expect(p.fullTrip.skipped, 1);
      expect(p.selection!.legs, 0, reason: 'pending (D4)');
      expect(p.selection!.days, 2);
      expect(p.selection!.realTimeLengths, {'1.0': 10.0});
      expect(p.selectionError, isNull);
    });

    test("a selection's error is read, with its days null, absent or set",
        () {
      for (final error in [
        {'code': 'nothing_to_animate', 'message': 'Nothing', 'days': null},
        {'code': 'nothing_to_animate', 'message': 'Nothing'},
        {
          'code': 'days_outside_trip',
          'message': 'Outside',
          'days': ['2026-01-01'],
        },
      ]) {
        final p = VideoPlan.fromJson(plan({
          'both_scopes': true,
          'selection': {
            'legs': 0,
            'clip_counts': {},
            'days': 0,
            'real_time_lengths': {},
            'skipped': [],
            'error': error,
          },
        }));
        expect(p.selectionError!.code, error['code']);
        expect(p.selectionError!.message, error['message']);
      }
    });

    test('an older server: no both_scopes, no selection', () {
      final p = VideoPlan.fromJson(plan());
      expect(p.bothScopes, isFalse);
      expect(p.selection, isNull);
      expect(p.selectionError, isNull);
      expect(VideoPlan.fromJson(plan({'both_scopes': false})).bothScopes,
          isFalse);
    });

    ApiException conflict(Map<String, dynamic> detail) =>
        ApiException(409, jsonEncode({'detail': detail}));

    test("a 409's bounds_required are read; absent, they are empty", () {
      final both = VideoConsentRequired.fromApiException(conflict({
        'code': 'consent_required',
        'message': 'm',
        'consent_required': [],
        'bounds_required': [8, 9],
      }))!;
      expect(both.activityIds, isEmpty);
      expect(both.boundsIds, [8, 9]);

      final older = VideoConsentRequired.fromApiException(conflict({
        'code': 'consent_required',
        'message': 'm',
        'consent_required': [7],
      }))!;
      expect(older.activityIds, [7]);
      expect(older.boundsIds, isEmpty);
    });
  });
}
