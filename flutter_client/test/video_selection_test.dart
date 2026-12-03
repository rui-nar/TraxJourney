// The days a "Selection only" video shows (docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md,
// D7, U6): the days the map highlights, read from a real ProjectNotifier's
// selection facet as `_showVideoDialog` reads it — multi-select days, one
// day, a selected activity or segment, filter-matched days — and the
// activities on those days by the map's day rule (D8), the only ones whose
// consent geometry a selection request may carry (D9).

import 'package:flutter_test/flutter_test.dart';

import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/projects/video_selection.dart';

/// 1: a ride on 1 June. s1: a train dated 2 June. 2: an undated walk after
/// it, on 2 June by the map's rule (D8). 3: a hike on 3 June. 4: a ride on
/// 5 June.
final _activities = <Map<String, dynamic>>[
  {'id': 1, 'type': 'Ride', 'start_date_local': '2024-06-01T09:00:00Z'},
  {'id': 2, 'type': 'Walk'},
  {'id': 3, 'type': 'Hike', 'start_date_local': '2024-06-03T09:00:00Z'},
  {'id': 4, 'type': 'Ride', 'start_date_local': '2024-06-05T09:00:00Z'},
];

final _items = <Map<String, dynamic>>[
  {'item_type': 'activity', 'activity_id': 1},
  {
    'item_type': 'segment',
    'segment': {'id': 11, 'date': '2024-06-02', 'segment_type': 'train'},
  },
  {'item_type': 'activity', 'activity_id': 2},
  {'item_type': 'activity', 'activity_id': 3},
  {'item_type': 'activity', 'activity_id': 4},
];

ProjectNotifier _notifier() {
  final n = ProjectNotifier(ProjectService());
  n.itemsFacetWriter.setActivities(_activities);
  n.itemsFacetWriter.setItems(_items);
  // Filters match over the trip's days (ProjectFilterMixin._matchingDays).
  n.itemsFacetWriter.setDayMeta({
    for (var d = 1; d <= 5; d++) '2024-06-0$d': <String, dynamic>{},
  });
  return n;
}

/// What `_showVideoDialog` hands the dialog.
VideoSelection? _selectionOf(ProjectNotifier n) {
  final s = n.selectionFacet;
  return videoSelection(
    items: n.itemsFacet.items,
    activities: n.itemsFacet.activities,
    selectedDay: s.selectedDay,
    selectedDays: s.selectedDays,
    selectedActivityId: s.selectedActivityId,
    selectedSegmentId: s.selectedSegmentId,
  );
}

void main() {
  test('nothing selected: no selection, so "Selection only" is disabled', () {
    expect(_selectionOf(_notifier()), isNull);
  });

  test('a multi-day selection: those days and their activities', () {
    final n = _notifier()..selectDays({'2024-06-01', '2024-06-03'});
    final s = _selectionOf(n)!;
    expect(s.days, {'2024-06-01', '2024-06-03'});
    expect(s.activityIds, {1, 3});
  });

  test('a single day: that day, with an undated activity carried onto it '
      'by the day rule', () {
    final n = _notifier()..selectDay('2024-06-02');
    final s = _selectionOf(n)!;
    expect(s.days, {'2024-06-02'});
    expect(s.activityIds, {2});
  });

  test('a rest day: the day, and no activity', () {
    final n = _notifier()..selectDay('2024-06-04');
    final s = _selectionOf(n)!;
    expect(s.days, {'2024-06-04'});
    expect(s.activityIds, isEmpty);
  });

  test("a selected activity: its day, the undated one's carried day "
      'included', () {
    final n = _notifier()..selectActivity(3);
    expect(_selectionOf(n)!.days, {'2024-06-03'});

    n.selectActivity(2);
    final s = _selectionOf(n)!;
    expect(s.days, {'2024-06-02'});
    expect(s.activityIds, {2});
  });

  test('a selected segment: its day', () {
    final n = _notifier()..selectSegment(11);
    expect(_selectionOf(n)!.days, {'2024-06-02'});
  });

  test('a filter: the days it matches, as the map highlights them', () {
    final n = _notifier()..setFilters(activityTypes: {'ride'});
    final s = _selectionOf(n)!;
    expect(s.days, {'2024-06-01', '2024-06-05'});
    expect(s.activityIds, {1, 4});
  });

  test('a filter matching no day selects nothing', () {
    final n = _notifier()..setFilters(activityTypes: {'swim'});
    expect(_selectionOf(n), isNull);
  });
}
