/// Authenticated images loaded through [ApiClient] (issue #703).
///
/// `Image.network` with an `Authorization` header sends the token past
/// [ApiClient], so a 401 that ends the session never reached its check: the
/// photo just broke and the app stayed signed in. [ApiImage] fetches through
/// [ApiClient.getRaw] instead, with its session check, timeout and errors.
library;

import 'dart:async';
import 'dart:ui' as ui;

import 'package:flutter/foundation.dart';
import 'package:flutter/painting.dart';

import 'client.dart';

/// The bytes at [url], an absolute URL this API serves (`baseUrl` plus the
/// path, as the screens build them), fetched through [api] with its token.
///
/// Throws [ApiException] on a non-2xx answer, and [ArgumentError] without
/// sending anything when [url] is not [api]'s: the token must not leave for
/// another host.
Future<Uint8List> fetchApiBytes(ApiClient api, String url) async {
  if (!url.startsWith(api.baseUrl) || !api.isOwnApiUrl(Uri.parse(url))) {
    throw ArgumentError.value(url, 'url', 'not under "${api.baseUrl}"');
  }
  final res = await api.getRaw(url.substring(api.baseUrl.length));
  return res.bodyBytes;
}

/// An image at [url] on our API, loaded through [api] (see [fetchApiBytes]).
///
/// Keyed by [url] alone, as `NetworkImage` is, so the image cache behaves as
/// it did. A failed load reports an error, so an `Image`'s `errorBuilder`
/// runs as it does for `NetworkImage`.
@immutable
class ApiImage extends ImageProvider<ApiImage> {
  const ApiImage(this.api, this.url);

  final ApiClient api;
  final String url;

  @override
  Future<ApiImage> obtainKey(ImageConfiguration configuration) =>
      SynchronousFuture<ApiImage>(this);

  @override
  ImageStreamCompleter loadImage(ApiImage key, ImageDecoderCallback decode) =>
      MultiFrameImageStreamCompleter(
        codec: _loadAsync(key, decode),
        scale: 1.0,
        debugLabel: key.url,
        informationCollector: () => <DiagnosticsNode>[
          DiagnosticsProperty<ImageProvider>('Image provider', this),
          DiagnosticsProperty<ApiImage>('Image key', key),
        ],
      );

  static Future<ui.Codec> _loadAsync(
      ApiImage key, ImageDecoderCallback decode) async {
    try {
      final bytes = await fetchApiBytes(key.api, key.url);
      if (bytes.isEmpty) throw StateError('${key.url} is an empty file');
      return await decode(await ui.ImmutableBuffer.fromUint8List(bytes));
    } catch (_) {
      // As NetworkImage does: drop the failed entry so a later build retries
      // instead of showing the cached error for good.
      scheduleMicrotask(
          () => PaintingBinding.instance.imageCache.evict(key));
      rethrow;
    }
  }

  @override
  bool operator ==(Object other) => other is ApiImage && other.url == url;

  @override
  int get hashCode => url.hashCode;

  @override
  String toString() => '${objectRuntimeType(this, 'ApiImage')}("$url")';
}
