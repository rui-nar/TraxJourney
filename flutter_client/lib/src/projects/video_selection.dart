/// The days a "Selection only" video shows (docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md,
/// D7): the days the map highlights, by the map's own day rule
/// ([buildDayIndex] / [dayForSelection]), so the video and the map can't
/// disagree on what is selected.
library;

import 'map_panel.dart' show buildDayIndex, dayForSelection;

/// A selection's day keys ("YYYY-MM-DD"), sent as the request's `days`, and
/// the activities on those days by the same rule — the only ones whose
/// consent geometry a selection request may carry (D9).
typedef VideoSelection = ({Set<String> days, Set<int> activityIds});

/// The selection a video can show, or null when nothing is selected (then
/// "Selection only" is disabled). In the map's order: the multi-select or
/// filter-matched [selectedDays] when not empty, else [selectedDay], else
/// the day of the selected activity or segment.
VideoSelection? videoSelection({
  required List<Map<String, dynamic>> items,
  required List<Map<String, dynamic>> activities,
  String? selectedDay,
  Set<String> selectedDays = const {},
  dynamic selectedActivityId,
  dynamic selectedSegmentId,
}) {
  final Set<String> days;
  if (selectedDays.isNotEmpty) {
    days = Set.of(selectedDays);
  } else if (selectedDay != null) {
    days = {selectedDay};
  } else {
    final day = dayForSelection(items, activities,
        activityId: selectedActivityId,
        segmentId: selectedSegmentId?.toString());
    if (day == null) return null;
    days = {day};
  }
  final index = buildDayIndex(items, {for (final a in activities) a['id']: a});
  return (
    days: days,
    activityIds: {
      for (final d in days)
        for (final id in index[d]?.actIds ?? const <String>{})
          if (int.tryParse(id) != null) int.parse(id),
    },
  );
}
