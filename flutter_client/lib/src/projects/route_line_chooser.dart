/// The rail-line choice for a train segment (issue #780): the quiet hint under
/// the segment, the "chosen line could not be drawn" notice, and the chooser
/// (a bottom sheet on a narrow screen, a dialog on a wide one) with a map
/// preview of every line.
///
/// Reads the segment fields `route_lines`, `route_line`, `route_line_prefer`
/// and `route_line_lost`. A server that predates them sends none, so none of
/// this shows.
library;

import 'package:flutter_map/flutter_map.dart';
import 'package:latlong2/latlong.dart';
import 'package:material_ui/material_ui.dart';

import '../core/brand.dart';
import '../core/design_tokens.dart';
import '../map/polyline_decoder.dart';
import 'project_notifier.dart';

/// Below this width the chooser is a bottom sheet, above it a dialog.
const double kRouteLineSheetBreakpoint = 600;

/// The segment's `route_lines` entries, as maps. Empty when it has none.
List<Map<String, dynamic>> routeLinesOf(Map<String, dynamic> seg) {
  final raw = seg['route_lines'];
  if (raw is! List) return const [];
  return [
    for (final l in raw)
      if (l is Map) Map<String, dynamic>.from(l),
  ];
}

/// The relation ids of the user's choice; empty when there is none.
List<int> routeLinePreferOf(Map<String, dynamic> seg) {
  final raw = seg['route_line_prefer'];
  if (raw is! List) return const [];
  return [for (final v in raw) if (v is num) v.toInt()];
}

/// Whether the segment is a resolved, hand-unedited train route that follows
/// the rail lines: the condition under which a hint or notice may show.
bool _isRailTrainResolved(Map<String, dynamic> seg, String? segType) {
  final type = segType ?? (seg['route_mode'] == 'rail' ? 'train' : null);
  return type == 'train' &&
      seg['route_mode'] == 'rail' &&
      seg['route_status'] == 'resolved' &&
      seg['route_edited'] != true;
}

/// Whether the quiet hint shows: at least 2 lines on a resolved, undegraded,
/// unedited rail train.
bool showsRouteLineHint(Map<String, dynamic> seg, String? segType) =>
    _isRailTrainResolved(seg, segType) &&
    seg['route_degraded'] != true &&
    routeLinesOf(seg).length >= 2 &&
    seg['route_line_lost'] != true;

/// Whether the "chosen line could not be drawn" notice shows. It does not
/// depend on the number of lines, nor on the route being degraded: a degraded
/// result is exactly what a lost line often leaves behind.
bool showsRouteLineLostNotice(Map<String, dynamic> seg, String? segType) =>
    _isRailTrainResolved(seg, segType) && seg['route_line_lost'] == true;

String _km(num v) {
  final d = v.toDouble();
  return '${d == d.roundToDouble() ? d.round() : d.toStringAsFixed(1)} km';
}

/// The line the segment is drawn with, or null when it is not among the lines.
Map<String, dynamic>? _drawnLine(Map<String, dynamic> seg) {
  final key = seg['route_line'];
  for (final l in routeLinesOf(seg)) {
    if (l['key'] == key) return l;
  }
  return null;
}

/// The line the user chose, found by its relation ids, or null.
Map<String, dynamic>? _chosenLine(Map<String, dynamic> seg) {
  final prefer = routeLinePreferOf(seg).toSet();
  if (prefer.isEmpty) return null;
  for (final l in routeLinesOf(seg)) {
    final ids = (l['relation_ids'] as List? ?? const []).whereType<num>();
    if (ids.any((i) => prefer.contains(i.toInt()))) return l;
  }
  return null;
}

/// What a segment's "Line" row and chooser call the current choice.
String routeLineChoiceLabel(Map<String, dynamic> seg) {
  if (routeLinePreferOf(seg).isEmpty) return 'Automatic';
  return (_chosenLine(seg)?['label'] as String?) ?? 'Chosen line';
}

/// The quiet line under a segment: "via X · 438 km · 1 other line ›". Tapping
/// it opens the chooser.
class RouteLineHint extends StatelessWidget {
  final Map<String, dynamic> seg;
  final VoidCallback onTap;
  const RouteLineHint({super.key, required this.seg, required this.onTap});

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final lines = routeLinesOf(seg);
    final drawn = _drawnLine(seg);
    final others = lines.length - (drawn == null ? 0 : 1);
    final parts = <String>[
      if (drawn != null) drawn['label'] as String? ?? 'Line',
      if (drawn != null && drawn['length_km'] is num)
        _km(drawn['length_km'] as num),
      others == 1 ? '1 other line' : '$others other lines',
    ];
    return InkWell(
      onTap: onTap,
      child: Text(
        '${parts.join(' · ')} ›',
        style: theme.textTheme.labelSmall
            ?.copyWith(color: theme.colorScheme.onSurfaceVariant),
      ),
    );
  }
}

/// Replaces the hint when the user's chosen line was not drawn. The chooser
/// opens only with at least 2 lines; the dismiss button always works.
class RouteLineLostNotice extends StatelessWidget {
  final Map<String, dynamic> seg;
  final VoidCallback onOpen;
  final VoidCallback onDismiss;
  const RouteLineLostNotice({
    super.key,
    required this.seg,
    required this.onOpen,
    required this.onDismiss,
  });

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final n = routeLinesOf(seg).length;
    final canOpen = n >= 2;
    final text = Text(
      canOpen
          ? 'Your chosen line could not be drawn · $n lines ›'
          : 'Your chosen line could not be drawn',
      style: theme.textTheme.labelSmall
          ?.copyWith(color: theme.colorScheme.onSurfaceVariant),
    );
    return Row(mainAxisSize: MainAxisSize.min, children: [
      Flexible(
        child: canOpen ? InkWell(onTap: onOpen, child: text) : text,
      ),
      const SizedBox(width: 4),
      IconButton(
        key: const ValueKey('route_line_notice_dismiss'),
        icon: const Icon(Icons.close, size: 12),
        tooltip: 'Dismiss',
        visualDensity: VisualDensity.compact,
        padding: EdgeInsets.zero,
        constraints: const BoxConstraints(),
        onPressed: onDismiss,
      ),
    ]);
  }
}

/// Outcome of the chooser: the key to send, null meaning "Automatic".
typedef RouteLinePick = ({String? key});

/// Opens the chooser for [seg] and, on Save, sends the pick through
/// [ProjectNotifier.setRouteLine]. [force] is passed on for a manually edited
/// segment whose edits the caller has already had confirmed.
Future<void> showRouteLineChooser(
  BuildContext context,
  ProjectNotifier notifier,
  Map<String, dynamic> seg, {
  bool force = false,
}) async {
  final segId = seg['id']?.toString();
  if (segId == null) return;
  final messenger = ScaffoldMessenger.maybeOf(context);
  final narrow =
      MediaQuery.sizeOf(context).width < kRouteLineSheetBreakpoint;
  final chooser = RouteLineChooser(
    lines: routeLinesOf(seg),
    prefer: routeLinePreferOf(seg),
    drawnKey: seg['route_line'] as String?,
    onCancel: (ctx) => Navigator.of(ctx).pop(),
    onSave: (ctx, key) => Navigator.of(ctx).pop<RouteLinePick>((key: key)),
  );
  final RouteLinePick? pick;
  if (narrow) {
    pick = await showModalBottomSheet<RouteLinePick>(
      context: context,
      isScrollControlled: true,
      showDragHandle: true,
      builder: (_) => chooser,
    );
  } else {
    pick = await showDialog<RouteLinePick>(
      context: context,
      builder: (_) => Dialog(
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 560),
          child: chooser,
        ),
      ),
    );
  }
  if (pick == null || !notifier.isAlive) return;
  try {
    await notifier.setRouteLine(segId, key: pick.key, force: force);
  } catch (e) {
    if (!notifier.isAlive) return;
    messenger?.showSnackBar(const SnackBar(
      content: Text('Could not change the line'),
      duration: Duration(seconds: 5),
    ));
  }
}

/// Dismiss the notice: drops the choice, keeps the drawn track.
Future<void> dismissRouteLineChoice(
  BuildContext context,
  ProjectNotifier notifier,
  String segId,
) async {
  final messenger = ScaffoldMessenger.maybeOf(context);
  try {
    await notifier.setRouteLine(segId, key: null);
  } catch (e) {
    if (!notifier.isAlive) return;
    messenger?.showSnackBar(const SnackBar(
      content: Text('Could not change the line'),
      duration: Duration(seconds: 5),
    ));
  }
}

/// The chooser's content: a map of every line, then "Automatic" and one radio
/// tile per line, with Cancel and Save.
class RouteLineChooser extends StatefulWidget {
  final List<Map<String, dynamic>> lines;

  /// Relation ids of the current choice; empty means "Automatic".
  final List<int> prefer;

  /// Key of the line currently drawn.
  final String? drawnKey;

  final void Function(BuildContext context) onCancel;

  /// Called with the picked key; null means "Automatic".
  final void Function(BuildContext context, String? key) onSave;

  const RouteLineChooser({
    super.key,
    required this.lines,
    required this.prefer,
    required this.drawnKey,
    required this.onCancel,
    required this.onSave,
  });

  @override
  State<RouteLineChooser> createState() => _RouteLineChooserState();
}

class _RouteLineChooserState extends State<RouteLineChooser> {
  /// Radio value of "Automatic".
  static const _auto = '';

  /// The current choice named a line that is no longer offered: no tile is
  /// selected, and "Automatic" stays pickable.
  static const _missing = '\u0000missing';

  late final String _current;
  late String _selected;
  late final Map<String, List<LatLng>> _previews;

  @override
  void initState() {
    super.initState();
    final prefer = widget.prefer.toSet();
    if (prefer.isEmpty) {
      _current = _auto;
    } else {
      var found = _missing;
      for (final l in widget.lines) {
        final ids = (l['relation_ids'] as List? ?? const []).whereType<num>();
        if (ids.any((i) => prefer.contains(i.toInt()))) {
          found = l['key'] as String;
          break;
        }
      }
      _current = found;
    }
    _selected = _current;
    _previews = {
      for (final l in widget.lines)
        l['key'] as String: _decode(l['preview']),
    };
  }

  static List<LatLng> _decode(Object? encoded) {
    if (encoded is! String || encoded.isEmpty) return const [];
    try {
      return [
        for (final p in decodePolyline(encoded)) LatLng(p.lat, p.lon),
      ];
    } catch (_) {
      return const []; // a malformed preview draws nothing, not a red screen
    }
  }

  Widget _map(ThemeData theme) {
    final all = [for (final p in _previews.values) ...p];
    final selectedKey = _selected == _auto || _selected == _missing
        ? null
        : _selected;
    // Unselected lines first, so the selected one is drawn on top.
    final polylines = <Polyline>[
      for (final e in _previews.entries)
        if (e.key != selectedKey && e.value.length >= 2)
          Polyline(
            points: e.value,
            color: theme.colorScheme.outline,
            strokeWidth: 3,
            pattern: StrokePattern.dashed(segments: const [8, 6]),
          ),
      if (selectedKey != null && (_previews[selectedKey]?.length ?? 0) >= 2)
        Polyline(
          points: _previews[selectedKey]!,
          color: kColorTrain,
          strokeWidth: 4,
        ),
    ];
    return SizedBox(
      height: 220,
      child: ClipRect(
        child: FlutterMap(
          options: MapOptions(
            initialCenter: all.isEmpty ? const LatLng(48, 8) : all.first,
            initialZoom: 5,
            initialCameraFit: all.length >= 2
                ? CameraFit.coordinates(
                    coordinates: all, padding: const EdgeInsets.all(24))
                : null,
            interactionOptions: const InteractionOptions(
              flags: InteractiveFlag.all & ~InteractiveFlag.rotate,
            ),
          ),
          children: [
            TileLayer(
              urlTemplate: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
              userAgentPackageName: kAppPackageId,
              maxNativeZoom: 19,
            ),
            if (polylines.isNotEmpty) PolylineLayer(polylines: polylines),
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return SafeArea(
      child: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 8, 20, 8),
              child: Text('Choose the rail line',
                  style: theme.textTheme.titleMedium),
            ),
            _map(theme),
            RadioGroup<String>(
              groupValue: _selected,
              onChanged: (v) {
                if (v != null) setState(() => _selected = v);
              },
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  const RadioListTile<String>(
                    value: _auto,
                    title: Text('Automatic'),
                    subtitle:
                        Text('Picks the line that best fits the stations'),
                  ),
                  for (final l in widget.lines)
                    RadioListTile<String>(
                      value: l['key'] as String,
                      title: Text(l['label'] as String? ?? 'Line'),
                      subtitle: Text([
                        if (l['length_km'] is num) _km(l['length_km'] as num),
                        if (l['shortest'] == true) 'shortest',
                        if (l['key'] == widget.drawnKey) 'drawn now',
                      ].join(' · ')),
                    ),
                ],
              ),
            ),
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 4, 20, 12),
              child: Row(
                mainAxisAlignment: MainAxisAlignment.end,
                children: [
                  TextButton(
                    onPressed: () => widget.onCancel(context),
                    child: const Text('Cancel'),
                  ),
                  const SizedBox(width: 8),
                  FilledButton(
                    onPressed: _selected == _current
                        ? null
                        : () => widget.onSave(
                            context, _selected == _auto ? null : _selected),
                    child: const Text('Save'),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}
