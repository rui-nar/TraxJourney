/// ApiImage loads an authenticated photo through ApiClient — issue #703.
///
/// So the photo's request carries the token, a session-ended 401 on it signs
/// the device out, and any failure still reaches the `Image`'s errorBuilder
/// as `NetworkImage`'s did.
library;

import 'dart:async';
import 'dart:convert';

import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:traxjourney_client/src/api/api_image.dart';
import 'package:traxjourney_client/src/api/client.dart';

import '../helpers/signed_in.dart';

const _base = 'https://api.test';
const _thumb = '$_base/api/memories/1/photos/u1/thumb';

final _png = base64Decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0l'
    'EQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=');

http.Response _sessionEnded() => http.Response('{"detail":"Session expired"}', 401,
    headers: {'www-authenticate': 'Bearer error="invalid_token"'});

void main() {
  late List<http.Request> sent;
  late http.Response Function() respond;
  late int fired;
  late ApiClient client;
  late String token;

  setUp(() {
    sent = [];
    fired = 0;
    token = fakeJwt(sub: 7);
    client = ApiClient(
        baseUrl: _base,
        httpClient: MockClient((req) async {
          sent.add(req);
          return respond();
        }))
      ..setToken(token)
      ..onSessionEnded = () => fired++;
  });

  tearDown(() {
    PaintingBinding.instance.imageCache
      ..clear()
      ..clearLiveImages();
  });

  /// Resolves [provider] and waits for its image or its error.
  Future<Object?> resolve(ImageProvider provider) {
    final done = Completer<Object?>();
    provider.resolve(ImageConfiguration.empty).addListener(ImageStreamListener(
          (image, _) => done.complete(image),
          onError: (error, _) => done.complete(error),
        ));
    return done.future;
  }

  testWidgets('loads the bytes through ApiClient with the token',
      (tester) async {
    respond = () => http.Response.bytes(_png, 200);

    final result =
        await tester.runAsync(() => resolve(ApiImage(client, _thumb)));

    expect(result, isA<ImageInfo>());
    (result as ImageInfo).dispose();
    expect(sent.single.url.toString(), _thumb,
        reason: 'getRaw is given the path, not baseUrl twice');
    expect(sent.single.headers['Authorization'], 'Bearer $token');
  });

  testWidgets('a session-ended 401 fires onSessionEnded', (tester) async {
    respond = _sessionEnded;

    final result =
        await tester.runAsync(() => resolve(ApiImage(client, _thumb)));

    expect(result, isA<ApiException>());
    expect(fired, 1);
  });

  testWidgets("a 404 reaches the Image's errorBuilder", (tester) async {
    respond = () => http.Response('{"detail":"Not found"}', 404);

    await tester.pumpWidget(Directionality(
      textDirection: TextDirection.ltr,
      child: Image(
        image: ApiImage(client, _thumb),
        errorBuilder: (_, _, _) => const Text('broken'),
      ),
    ));
    await tester.runAsync(() => Future<void>.delayed(
        const Duration(milliseconds: 50)));
    await tester.pump();

    expect(find.text('broken'), findsOneWidget);
    expect(fired, 0);
  });

  testWidgets('refuses a URL outside baseUrl without sending it',
      (tester) async {
    respond = () => http.Response.bytes(_png, 200);

    final result = await tester.runAsync(
        () => resolve(ApiImage(client, 'https://other.host/a.jpg')));

    expect(result, isA<ArgumentError>());
    expect(sent, isEmpty);
  });

  test('two providers with the same URL are equal', () {
    final other = ApiClient(baseUrl: _base);
    expect(ApiImage(client, _thumb), ApiImage(other, _thumb));
    expect(ApiImage(client, _thumb).hashCode, ApiImage(other, _thumb).hashCode);
    expect(ApiImage(client, _thumb), isNot(ApiImage(client, '$_thumb?v=2')));
  });
}
