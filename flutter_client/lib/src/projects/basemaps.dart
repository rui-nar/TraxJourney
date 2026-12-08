/// Basemap tile URL constants shared between manage, view, and share screens.
library;

import 'package:flutter/foundation.dart' show ValueNotifier;
import 'package:vector_map_tiles/vector_map_tiles.dart' show VectorTileLayerMode;

// ── Vector tile render mode ──────────────────────────────────────────────────
// `vector` re-paints the whole basemap on every pumped frame (smooth continuous
// zoom, but ~70ms raster/frame on CanvasKit — it bleeds into unrelated frames
// such as activity-panel scrolling and drops fps to single digits). `raster`
// renders each tile to a cached bitmap once, so a static map composites in
// ~1ms (smooth scroll, but tiles look briefly soft mid-zoom).
//
// PARKED on `vector` (the original behaviour) while we evaluate whether the
// build-side fixes make vector scrolling acceptable. Opt into raster with:
//   --dart-define=MAP_TILE_MODE=raster   (dev-client.ps1 -RasterMap)
const String _kTileMode =
    String.fromEnvironment('MAP_TILE_MODE', defaultValue: 'vector');
const VectorTileLayerMode kVectorTileMode = _kTileMode == 'raster'
    ? VectorTileLayerMode.raster
    : VectorTileLayerMode.vector;

/// Live override for [kVectorTileMode], so the two modes can be compared on
/// one build instead of needing a custom `--dart-define` APK (issue #276).
///
/// The parking decision above was made on a CanvasKit measurement and has
/// never been tested against a long trip on a real device, where raster
/// frame cost tripled while our own overlay counts stayed flat. A settings
/// toggle turns that from an argument into an experiment.
final ValueNotifier<VectorTileLayerMode> mapTileModeNotifier =
    ValueNotifier<VectorTileLayerMode>(kVectorTileMode);

/// SharedPreferences key for [mapTileModeNotifier].
const kMapTileModePref = 'map_tile_mode';

// ── Zoom bounds ──────────────────────────────────────────────────────────────
/// Hard upper bound for the interactive map camera zoom.
///
/// vector_map_tiles' internal `_ZoomScaler` precomputes a scale table for zoom
/// levels 0..23 (a fixed 24-entry list) and indexes it directly by tile zoom,
/// with no clamping. In vector mode the layer's `maximumZoom` is NOT applied to
/// the camera, so without a `MapOptions.maxZoom` a pinch gesture can drive the
/// camera (hence the tile zoom = floor(cameraZoom + offset)) past 23 and crash
/// with a RangeError. Capping the camera below that limit prevents it.
/// Must stay < 24; 22 also matches our raster `maxNativeZoom`.
const double kMaxMapZoom = 22;

// ── Provider flag ──────────────────────────────────────────────────────────────
// Toggle via --dart-define=BASEMAP_PROVIDER=ESRI (default MAPBOX).
const _kProvider =
    String.fromEnvironment('BASEMAP_PROVIDER', defaultValue: 'MAPBOX');
const kUseMapbox = _kProvider == 'MAPBOX';

// ── Mapbox ─────────────────────────────────────────────────────────────────────
const kMapboxToken = String.fromEnvironment('MAPBOX_TOKEN');

/// Mapbox Styles API raster tiles for the custom satellite style.
/// Used in view / share mode. City/town/village labels are baked into the
/// style itself (added directly in Mapbox Studio, issue #75 — the original
/// style only had continent/country/state layers, so no separate client-side
/// labels overlay is needed).
/// RetinaMode in TileLayer fetches zoom+1 tiles on high-DPI screens → sharp.
const kMapboxViewUrl =
    'https://api.mapbox.com/styles/v1/port82/cmruthwat00eq01sc6q7qdtya/tiles/256/{z}/{x}/{y}'
    '?access_token=$kMapboxToken';

/// Mapbox outdoors — labelled street/terrain map for manage mode (raster tile path).
const kMapboxManageUrl =
    'https://api.mapbox.com/styles/v1/mapbox/outdoors-v12/tiles/256/{z}/{x}/{y}'
    '?access_token=$kMapboxToken';

/// Mapbox satellite-streets vector style — satellite imagery + vector labels.
/// Used in view / share mode (vector tile path via VectorTileLayer).
/// {key} is replaced at runtime by StyleUriMapper with kMapboxToken.
//const kMapboxViewStyleUri =
//    'mapbox://styles/mapbox/satellite-streets-v12?access_token={key}';
const kMapboxViewStyleUri = 'mapbox://styles/port82/cmruthwat00eq01sc6q7qdtya?access_token={key}';
/// Mapbox outdoors vector style — terrain + streets for manage mode.
/// Used in manage mode (vector tile path via VectorTileLayer).
/// {key} is replaced at runtime by StyleUriMapper with kMapboxToken.
const kMapboxManageStyleUri =
    'mapbox://styles/mapbox/outdoors-v12?access_token={key}';

// ── Esri (legacy, kept for fallback via BASEMAP_PROVIDER=ESRI) ─────────────────

/// CartoDB Voyager — labelled street/terrain map; used in manage mode.
/// Requires [kManageBasemapSubdomains] in the TileLayer `subdomains` param.
const kManageBasemapUrl =
    'https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}.png';
const kManageBasemapSubdomains = ['a', 'b', 'c', 'd'];

/// Esri World Imagery — satellite; used in view and share mode.
const kViewBasemapUrl =
    'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';

/// Esri World Boundaries and Places — transparent label/border overlay.
/// Stack on top of [kViewBasemapUrl] to add city names, country borders, etc.
const kViewLabelsUrl =
    'https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}';

/// The map credit printed on every share image, which is drawn on the Esri
/// tiles above whatever the provider flag says (BRAND_MARK_PLAN D8). Not an
/// option: the provider's terms ask for it.
const kShareImageCredit = '© Esri';

// ── Resolved raster URLs (consumed by all screens) ────────────────────────────

const kActiveViewBasemapUrl =
    kUseMapbox ? kMapboxViewUrl : kViewBasemapUrl;

/// Labels overlay for the VIEW map raster path.
/// Null on the Mapbox path — labels are baked into kMapboxViewUrl's own style
/// now (issue #75). Still needed on the ESRI fallback path, since Esri World
/// Imagery is bare satellite imagery with no labels of its own.
const String? kActiveViewLabelsOverlayUrl = kUseMapbox ? null : kViewLabelsUrl;

const List<String> kActiveViewLabelsSubdomains = [];

const kActiveManageBasemapUrl =
    kUseMapbox ? kMapboxManageUrl : kManageBasemapUrl;

const List<String> kActiveManageSubdomains =
    kUseMapbox ? [] : kManageBasemapSubdomains;

// ── Resolved vector style URIs (null when ESRI provider is selected) ──────────

/// Mapbox vector style URI for view / share mode.
/// Intentionally null: the satellite view uses the Mapbox Styles API raster
/// tile endpoint (kMapboxViewUrl) with RetinaMode instead of VectorTileLayer.
/// VectorTileLayer hardcodes 256 px tiles with no override → blurry on HiDPI.
/// Raster TileLayer + RetinaMode.isHighDensity requests zoom+1 tiles → sharp.
const String? kActiveViewStyleUri = null;

/// Mapbox vector style URI for manage mode.
/// Null when using the ESRI raster fallback.
const String? kActiveManageStyleUri =
    kUseMapbox ? kMapboxManageStyleUri : null;
