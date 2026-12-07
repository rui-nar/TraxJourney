/// Store purchases reaching the server (#581, D13).
///
/// What must hold: a purchase is completed with the store only once the server
/// has recorded it — or refused it for good as another account's — so every
/// other failure leaves the store a reason to deliver it again.
library;

import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/billing/billing_service.dart';
import 'package:traxjourney_client/src/billing/purchase_sync.dart';
import 'package:traxjourney_client/src/billing/store_purchases.dart';

const _jws = 'eyJhbGciOiJFUzI1NiJ9.transaction.signature';
const _token = 'play-purchase-token-0001';

/// What `/me` and the verify routes answer once a purchase is recorded.
const _recorded = {
  'billing_enabled': true,
  'plan': 'tier_1',
  'status': 'active',
  'store': 'app_store',
};

StorePurchase _purchase({
  String productId = 'traxjourney.tier_1.monthly',
  StorePurchaseStatus status = StorePurchaseStatus.purchased,
  String verificationData = _jws,
  bool needsCompletion = true,
}) =>
    StorePurchase(
      productId: productId,
      status: status,
      verificationData: verificationData,
      needsCompletion: needsCompletion,
    );

/// Lets the stream deliver and the requests answer.
Future<void> _settle() async {
  for (var i = 0; i < 20; i++) {
    await Future<void>.delayed(Duration.zero);
  }
}

void main() {
  late ApiClient previousApi;
  late List<http.Request> requests;
  late http.Response Function(http.Request) respond;

  setUp(() {
    previousApi = api;
    requests = [];
    respond = (_) => http.Response(jsonEncode(_recorded), 200);
    api = ApiClient(
      baseUrl: '',
      httpClient: MockClient((request) async {
        requests.add(request);
        return respond(request);
      }),
    )..setToken('session');
  });

  tearDown(() => api = previousApi);

  PurchaseSync startSync(FakeStorePurchases store) {
    final sync = PurchaseSync(store)..start();
    addTearDown(sync.dispose);
    addTearDown(store.close);
    return sync;
  }

  test('completes_after_server_accepts', () async {
    final store = FakeStorePurchases();
    final sync = startSync(store);

    store.emit([_purchase()]);
    await _settle();

    expect(requests.single.url.path, '/api/billing/app-store/transactions');
    expect(jsonDecode(requests.single.body), {'signed_transaction': _jws});
    expect(store.completed.single.verificationData, _jws);
    expect(sync.status.value?.plan, 'tier_1');
    expect(sync.status.value?.store, 'app_store');
    expect(sync.problem.value, isNull);
  });

  test('play_purchase_goes_to_the_play_route', () async {
    final store = FakeStorePurchases(store: kPlay);
    startSync(store);

    store.emit([
      _purchase(productId: 'traxjourney.tier_2', verificationData: _token),
    ]);
    await _settle();

    expect(requests.single.url.path, '/api/billing/play/purchases');
    expect(jsonDecode(requests.single.body),
        {'product_id': 'traxjourney.tier_2', 'purchase_token': _token});
    expect(store.completed, hasLength(1));
  });

  test('leaves_unfinished_on_502', () async {
    respond = (_) => http.Response(
        jsonEncode({'detail': 'The App Store could not be reached.'}), 502);
    final store = FakeStorePurchases();
    final sync = startSync(store);

    store.emit([_purchase()]);
    await _settle();

    expect(store.completed, isEmpty);
    expect(sync.problem.value?.kind, PurchaseProblemKind.notConfirmed);

    // Kept, and sent again: this time the server takes it.
    respond = (_) => http.Response(jsonEncode(_recorded), 200);
    await sync.retry();

    expect(requests, hasLength(2));
    expect(store.completed, hasLength(1));
    expect(sync.problem.value, isNull);
  });

  test('a refusal is left unfinished and reported with the server detail',
      () async {
    respond = (_) => http.Response(
        jsonEncode({'detail': 'The transaction could not be verified.'}), 400);
    final store = FakeStorePurchases();
    final sync = startSync(store);

    store.emit([_purchase()]);
    await _settle();

    expect(store.completed, isEmpty);
    expect(sync.problem.value?.kind, PurchaseProblemKind.refused);
    expect(sync.problem.value?.message, 'The transaction could not be verified.');
  });

  test('completes_and_reports_on_owned_by_other_account', () async {
    respond = (_) => http.Response(
        jsonEncode({
          'detail': 'This purchase belongs to another account.',
          'code': 'owned_by_other_account',
        }),
        409);
    final store = FakeStorePurchases();
    final sync = startSync(store);

    store.emit([_purchase()]);
    await _settle();

    expect(store.completed, hasLength(1));
    expect(sync.problem.value?.kind, PurchaseProblemKind.ownedByOtherAccount);
    expect(sync.problem.value?.message,
        'This purchase belongs to another TraxJourney account.');

    // Done with: a retry sends nothing.
    await sync.retry();
    expect(requests, hasLength(1));
  });

  test('another 409 is not taken for another account', () async {
    respond = (_) => http.Response(
        jsonEncode({'detail': 'Busy.', 'code': 'something_else'}), 409);
    final store = FakeStorePurchases();
    startSync(store);

    store.emit([_purchase()]);
    await _settle();

    expect(store.completed, isEmpty);
  });

  test('restored_purchases_go_through_the_same_path', () async {
    final store = FakeStorePurchases(store: kPlay)
      ..restorable = [
        _purchase(
          productId: 'traxjourney.tier_3',
          status: StorePurchaseStatus.restored,
          verificationData: _token,
        ),
      ];
    final sync = startSync(store);

    await sync.restore();
    await _settle();

    expect(store.restoreCalls, 1);
    expect(requests.single.url.path, '/api/billing/play/purchases');
    expect(jsonDecode(requests.single.body)['purchase_token'], _token);
    expect(store.completed, hasLength(1));
  });

  test('a restored purchase the store does not wait on is not completed',
      () async {
    final store = FakeStorePurchases()
      ..restorable = [
        _purchase(
            status: StorePurchaseStatus.restored, needsCompletion: false),
      ];
    final sync = startSync(store);

    await sync.restore();
    await _settle();

    expect(requests, hasLength(1));
    expect(store.completed, isEmpty);
    expect(sync.status.value?.plan, 'tier_1');
  });

  test('passes_account_token_as_application_user_name', () async {
    const product =
        StoreProduct(id: 'traxjourney.tier_2.monthly', price: '€4.99');
    final store = FakeStorePurchases(catalogue: {product.id: product});
    final sync = startSync(store);
    final account = BillingStatus.fromJson({
      'billing_enabled': true,
      'store_account_token': '3f0c2a52-1d4e-4c8e-9a51-0e7f9b1c2d3e',
    });

    await sync.buy(product, account: account);
    await sync.changeTier(product,
        fromProductId: 'traxjourney.tier_1.monthly',
        change: TierChange.upgrade,
        account: account);

    expect(store.buys.map((b) => b.applicationUserName), [
      '3f0c2a52-1d4e-4c8e-9a51-0e7f9b1c2d3e',
      '3f0c2a52-1d4e-4c8e-9a51-0e7f9b1c2d3e',
    ]);
    expect(store.buys.last.fromProductId, 'traxjourney.tier_1.monthly');
    expect(store.buys.last.change, TierChange.upgrade);
  });

  test('no purchase starts without an account token', () async {
    const product = StoreProduct(id: 'traxjourney.tier_1.monthly', price: '€');
    final store = FakeStorePurchases();
    final sync = startSync(store);

    expect(() => sync.buy(product, account: BillingStatus.fromJson({})),
        throwsStateError);
    expect(store.buys, isEmpty);
  });

  test('android_start_resends_unacknowledged_past_purchases', () async {
    final store = FakeStorePurchases(
      store: kPlay,
      pastUnacknowledged: [
        _purchase(
          productId: 'traxjourney.tier_1',
          status: StorePurchaseStatus.restored,
          verificationData: _token,
        ),
      ],
    );
    startSync(store);
    await _settle();

    expect(store.pastPurchaseQueries, 1);
    expect(requests.single.url.path, '/api/billing/play/purchases');
    expect(jsonDecode(requests.single.body),
        {'product_id': 'traxjourney.tier_1', 'purchase_token': _token});
    expect(store.completed.single.verificationData, _token);
  });

  test('one purchase delivered twice at once is sent once', () async {
    final purchase = _purchase(
        productId: 'traxjourney.tier_1', verificationData: _token);
    final store =
        FakeStorePurchases(store: kPlay, pastUnacknowledged: [purchase]);
    startSync(store);
    store.emit([purchase]);
    await _settle();

    expect(requests, hasLength(1));
  });

  test('pending and cancelled purchases are not sent', () async {
    final store = FakeStorePurchases();
    startSync(store);

    store.emit([
      _purchase(status: StorePurchaseStatus.pending, needsCompletion: false),
      _purchase(
          verificationData: '',
          status: StorePurchaseStatus.canceled,
          needsCompletion: false),
    ]);
    await _settle();

    expect(requests, isEmpty);
    expect(store.completed, isEmpty);
  });

  test('a store error is reported', () async {
    final store = FakeStorePurchases();
    final sync = startSync(store);

    store.emit([
      const StorePurchase(
        productId: 'traxjourney.tier_1.monthly',
        status: StorePurchaseStatus.error,
        verificationData: '',
        errorMessage: 'Payment declined',
      ),
    ]);
    await _settle();

    expect(requests, isEmpty);
    expect(sync.problem.value?.kind, PurchaseProblemKind.store);
    expect(sync.problem.value?.message, 'Payment declined');
  });

  test('a purchase made while signed out is sent at the next sign-in',
      () async {
    api.clearToken();
    final store = FakeStorePurchases();
    final sync = startSync(store);
    final auth = ValueNotifier(0);
    addTearDown(auth.dispose);
    sync.followSignIn(auth);

    store.emit([_purchase()]);
    await _settle();
    expect(requests, isEmpty);
    expect(store.completed, isEmpty);

    api.setToken('session');
    auth.value++;
    await _settle();

    expect(requests, hasLength(1));
    expect(store.completed, hasLength(1));
  });
}
