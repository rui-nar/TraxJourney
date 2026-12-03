// The day of each activity/segment item, replayed from the fixture the server
// tests share (tests/fixtures/day_index_cases.json; plan
// docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md, D8). The server's `item_days`
// decides which items a "selection only" video draws, so the map highlight,
// the day list's segment date and the day-share image must put every item on
// the same day it does.

import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:latlong2/latlong.dart';
import 'package:traxjourney_client/src/projects/activity_panel.dart';
import 'package:traxjourney_client/src/projects/map_panel.dart';
import 'package:traxjourney_client/src/share/share_day_bounds.dart';

final List<Map<String, dynamic>> _cases = (jsonDecode(
        File('../tests/fixtures/day_index_cases.json').readAsStringSync())['cases']
    as List)
    .cast<Map<String, dynamic>>();

/// The fixture's `expected`, without the items on no day.
Map<String, String> _expected(Map<String, dynamic> c) => {
      for (final e in (c['expected'] as Map<String, dynamic>).entries)
        if (e.value != null) e.key: e.value as String,
    };

List<Map<String, dynamic>> _items(Map<String, dynamic> c) =>
    (c['items'] as List).cast<Map<String, dynamic>>();

List<Map<String, dynamic>> _activities(Map<String, dynamic> c) =>
    (c['activities'] as List).cast<Map<String, dynamic>>();

void main() {
  test('the fixture has cases', () => expect(_cases.length, greaterThan(6)));

  for (final c in _cases) {
    final name = c['name'] as String;
    final items = _items(c);
    final activities = _activities(c);
    final byId = {for (final a in activities) a['id']: a};

    test('buildDayIndex: $name', () {
      final got = <String, String>{};
      buildDayIndex(items, byId).forEach((day, ids) {
        for (final id in ids.actIds) {
          got['activity:$id'] = day;
        }
        for (final id in ids.segIds) {
          got['segment:$id'] = day;
        }
      });
      expect(got, _expected(c));
    });

    test('effectiveSegmentDate: $name', () {
      final expected = c['expected'] as Map<String, dynamic>;
      for (final key in expected.keys.where((k) => k.startsWith('segment:'))) {
        expect(
          ActivityPanel.effectiveSegmentDate(
              items, byId, key.substring('segment:'.length)),
          expected[key],
          reason: key,
        );
      }
    });

    test('dayRoutePoints: $name', () {
      // One distinct point per activity/segment, so the points a day returns
      // name the items it put on that day.
      final pointOf = <String, LatLng>{};
      final features = <Map<String, dynamic>>[];
      for (final item in items) {
        final isActivity = item['item_type'] == 'activity';
        if (!isActivity && item['item_type'] != 'segment') continue;
        final id = isActivity
            ? item['activity_id'].toString()
            : item['segment']['id'].toString();
        final key = isActivity ? 'activity:$id' : 'segment:$id';
        final n = pointOf.length.toDouble();
        pointOf[key] = LatLng(n, n + 100);
        features.add({
          'properties': isActivity
              ? {'type': 'activity', 'activity_id': id}
              : {'type': 'segment', 'segment_id': id},
          'geometry': {
            'type': 'LineString',
            'coordinates': [
              [n + 100, n],
            ],
          },
        });
      }
      final geo = {'features': features};
      final expected = _expected(c);
      for (final day in expected.values.toSet()) {
        final want = [
          for (final e in pointOf.entries)
            if (expected[e.key] == day) e.value,
        ];
        expect(
          dayRoutePoints(
              geo: geo, items: items, activities: activities, date: day),
          want,
          reason: day,
        );
      }
    });
  }
}
