/// The app stores' in-app purchase, behind an interface (#581).
///
/// [StorePurchases] is the one seam between the app and the `in_app_purchase`
/// plugin: [InAppStorePurchases] talks to the App Store or Google Play, and
/// [FakeStorePurchases] stands in for them in tests, the way
/// `test/helpers/fake_url_launcher.dart` stands in for `url_launcher`.
///
/// Products and purchases cross the seam as [StoreProduct] and
/// [StorePurchase], plain values that carry the plugin's own object along
/// for the calls that need it back, so nothing above this file imports the
/// plugin.
library;

import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:in_app_purchase/in_app_purchase.dart';
import 'package:in_app_purchase_android/billing_client_wrappers.dart';
import 'package:in_app_purchase_android/in_app_purchase_android.dart';

/// Store names, as `/me`'s `purchase_channels` and `store` spell them.
const String kAppStore = 'app_store';
const String kPlay = 'play';

/// Play sells each tier as one subscription with this base plan (D5).
const String kPlayBasePlan = 'monthly';

/// Where a purchase is in its life, as the store reports it.
enum StorePurchaseStatus {
  /// Waiting on something outside the app (Ask to Buy, a cash payment on
  /// Play). The store delivers it again once it resolves.
  pending,
  purchased,

  /// Delivered again by a restore (or, on Play, by the start-up query).
  restored,
  canceled,
  error,
}

/// Moving a running subscription up or down a tier (D5).
enum TierChange { upgrade, downgrade }

/// A product as the store sells it here: the price is the store's, localized.
class StoreProduct {
  final String id;
  final String title;

  /// Localized price with its currency, as the store formats it ("€2.99").
  final String price;
  final double rawPrice;
  final String currencyCode;

  /// The plugin's `ProductDetails`, for [StorePurchases.buy]. Null in tests.
  final Object? handle;

  const StoreProduct({
    required this.id,
    this.title = '',
    required this.price,
    this.rawPrice = 0,
    this.currencyCode = '',
    this.handle,
  });
}

/// A purchase the store delivered.
class StorePurchase {
  final String productId;
  final StorePurchaseStatus status;

  /// What the server verifies: the StoreKit 2 transaction's JWS on iOS, the
  /// purchase token on Play.
  final String verificationData;

  /// The store waits for [StorePurchases.complete]: an unfinished StoreKit
  /// transaction, or an unacknowledged Play purchase.
  final bool needsCompletion;

  /// The store's message, for [StorePurchaseStatus.error].
  final String errorMessage;

  /// The plugin's `PurchaseDetails`, for [StorePurchases.complete]. Null in
  /// tests.
  final Object? handle;

  const StorePurchase({
    required this.productId,
    required this.status,
    required this.verificationData,
    this.needsCompletion = false,
    this.errorMessage = '',
    this.handle,
  });
}

/// The store has no subscription on this device to change from.
class NoSubscriptionOnDevice implements Exception {
  final String productId;
  const NoSubscriptionOnDevice(this.productId);

  @override
  String toString() => 'NoSubscriptionOnDevice($productId)';
}

/// What the app needs from an app store.
abstract class StorePurchases {
  /// [kAppStore] or [kPlay]: which `/me` purchase channel this store is, and
  /// which server route verifies its purchases.
  String get store;

  /// Every purchase the store delivers: new ones, restored ones, and on iOS
  /// the unfinished ones of an earlier run. Listen from app start.
  Stream<List<StorePurchase>> get purchaseStream;

  /// The store can take a payment on this device.
  Future<bool> isAvailable();

  /// The products among [ids] the store sells; unknown ids are left out.
  Future<List<StoreProduct>> products(Set<String> ids);

  /// Starts buying [product]. [applicationUserName] is `/me`'s
  /// `store_account_token`. The outcome arrives on [purchaseStream].
  Future<bool> buy(StoreProduct product, {required String applicationUserName});

  /// Moves the subscription to [fromProductId] onto [to]. On Play this is a
  /// replacement (up: charged prorated now; down: at renewal). On iOS the
  /// tiers share one subscription group, so it is an ordinary [buy] and Apple
  /// applies the change. Throws [NoSubscriptionOnDevice] on Play when this
  /// device's Google account holds no [fromProductId] subscription.
  Future<bool> changeTier(
    StoreProduct to, {
    required String fromProductId,
    required TierChange change,
    required String applicationUserName,
  });

  /// Asks the store to deliver every purchase it holds again, as
  /// [StorePurchaseStatus.restored].
  Future<void> restore();

  /// Tells the store the purchase is delivered. Only after the server
  /// accepted it (D13).
  Future<void> complete(StorePurchase purchase);

  /// Play purchases not yet acknowledged, which Play does not deliver again by
  /// itself (D13). Always empty on iOS, where the stream does.
  Future<List<StorePurchase>> unacknowledgedPastPurchases();
}

/// The real stores, through the `in_app_purchase` plugin.
class InAppStorePurchases implements StorePurchases {
  InAppStorePurchases._(this.store, this._iap);

  /// The store of the platform the app runs on: iOS or Android only.
  factory InAppStorePurchases.forPlatform() {
    final store =
        defaultTargetPlatform == TargetPlatform.iOS ? kAppStore : kPlay;
    return InAppStorePurchases._(store, InAppPurchase.instance);
  }

  @override
  final String store;
  final InAppPurchase _iap;

  @override
  Stream<List<StorePurchase>> get purchaseStream => _iap.purchaseStream
      .map((list) => list.map(storePurchaseFrom).toList());

  @override
  Future<bool> isAvailable() => _iap.isAvailable();

  @override
  Future<List<StoreProduct>> products(Set<String> ids) async {
    final response = await _iap.queryProductDetails(ids);
    final details = store == kPlay
        ? playBasePlans(response.productDetails)
        : response.productDetails;
    return details.map(_productFrom).toList();
  }

  StoreProduct _productFrom(ProductDetails d) => StoreProduct(
        id: d.id,
        title: d.title,
        price: d.price,
        rawPrice: d.rawPrice,
        currencyCode: d.currencyCode,
        handle: d,
      );

  @override
  Future<bool> buy(StoreProduct product, {required String applicationUserName}) =>
      _iap.buyNonConsumable(
        purchaseParam: PurchaseParam(
          productDetails: product.handle! as ProductDetails,
          applicationUserName: applicationUserName,
        ),
      );

  @override
  Future<bool> changeTier(
    StoreProduct to, {
    required String fromProductId,
    required TierChange change,
    required String applicationUserName,
  }) async {
    if (store != kPlay) {
      return buy(to, applicationUserName: applicationUserName);
    }
    final past = await _android.queryPastPurchases();
    final old = past.pastPurchases
        .where((p) => p.productID == fromProductId)
        .firstOrNull;
    if (old == null) throw NoSubscriptionOnDevice(fromProductId);
    return _iap.buyNonConsumable(
      purchaseParam: GooglePlayPurchaseParam(
        productDetails: to.handle! as ProductDetails,
        applicationUserName: applicationUserName,
        changeSubscriptionParam: ChangeSubscriptionParam(
          oldPurchaseDetails: old,
          replacementMode: replacementModeFor(change),
        ),
      ),
    );
  }

  @override
  Future<void> restore() => _iap.restorePurchases();

  @override
  Future<void> complete(StorePurchase purchase) =>
      _iap.completePurchase(purchase.handle! as PurchaseDetails);

  @override
  Future<List<StorePurchase>> unacknowledgedPastPurchases() async {
    if (store != kPlay) return const [];
    final response = await _android.queryPastPurchases();
    return response.pastPurchases
        .where(isUnacknowledgedPlayPurchase)
        .map(storePurchaseFrom)
        .toList();
  }

  InAppPurchaseAndroidPlatformAddition get _android =>
      _iap.getPlatformAddition<InAppPurchaseAndroidPlatformAddition>();
}

/// The plugin's purchase as it crosses the seam.
@visibleForTesting
StorePurchase storePurchaseFrom(PurchaseDetails d) => StorePurchase(
      productId: d.productID,
      status: switch (d.status) {
        PurchaseStatus.pending => StorePurchaseStatus.pending,
        PurchaseStatus.purchased => StorePurchaseStatus.purchased,
        PurchaseStatus.restored => StorePurchaseStatus.restored,
        PurchaseStatus.canceled => StorePurchaseStatus.canceled,
        PurchaseStatus.error => StorePurchaseStatus.error,
      },
      verificationData: d.verificationData.serverVerificationData,
      needsCompletion: d.pendingCompletePurchase,
      errorMessage: d.error?.message ?? '',
      handle: d,
    );

/// Of Play's product details — one per offer of each base plan — the plain
/// [kPlayBasePlan] base plan of each product, without an offer (D5: free
/// trials and offer codes are outside what is sold).
@visibleForTesting
List<ProductDetails> playBasePlans(List<ProductDetails> details) =>
    details.where((d) {
      if (d is! GooglePlayProductDetails) return false;
      final index = d.subscriptionIndex;
      final offers = d.productDetails.subscriptionOfferDetails;
      if (index == null || offers == null) return false;
      final offer = offers[index];
      return offer.basePlanId == kPlayBasePlan && offer.offerId == null;
    }).toList();

/// Play's replacement mode for a tier change (D5): an upgrade is charged
/// prorated at once, a downgrade waits for the renewal.
@visibleForTesting
ReplacementMode replacementModeFor(TierChange change) => switch (change) {
      TierChange.upgrade => ReplacementMode.chargeProratedPrice,
      TierChange.downgrade => ReplacementMode.deferred,
    };

/// A Play purchase that is paid for and still waits for its acknowledgement.
@visibleForTesting
bool isUnacknowledgedPlayPurchase(GooglePlayPurchaseDetails p) =>
    p.billingClientPurchase.purchaseState == PurchaseStateWrapper.purchased &&
    !p.billingClientPurchase.isAcknowledged;

/// Stands in for a store: records what the app asks of it, and delivers what
/// the test emits.
class FakeStorePurchases implements StorePurchases {
  FakeStorePurchases({
    this.store = kAppStore,
    Map<String, StoreProduct>? catalogue,
    List<StorePurchase>? pastUnacknowledged,
  })  : catalogue = catalogue ?? {},
        pastUnacknowledged = pastUnacknowledged ?? [];

  @override
  final String store;

  /// Products the fake store sells, by id.
  final Map<String, StoreProduct> catalogue;

  /// What [unacknowledgedPastPurchases] answers.
  final List<StorePurchase> pastUnacknowledged;

  /// What [restore] delivers on the stream.
  List<StorePurchase> restorable = [];

  bool available = true;

  /// Every [buy] and [changeTier], in order.
  final List<FakeBuy> buys = [];

  /// Every purchase passed to [complete], in order.
  final List<StorePurchase> completed = [];

  int restoreCalls = 0;
  int pastPurchaseQueries = 0;

  final _controller = StreamController<List<StorePurchase>>.broadcast();

  /// Delivers [purchases] on [purchaseStream], as the store would.
  void emit(List<StorePurchase> purchases) => _controller.add(purchases);

  @override
  Stream<List<StorePurchase>> get purchaseStream => _controller.stream;

  @override
  Future<bool> isAvailable() async => available;

  @override
  Future<List<StoreProduct>> products(Set<String> ids) async =>
      ids.map((id) => catalogue[id]).whereType<StoreProduct>().toList();

  @override
  Future<bool> buy(StoreProduct product,
      {required String applicationUserName}) async {
    buys.add(FakeBuy(product.id, applicationUserName));
    return true;
  }

  @override
  Future<bool> changeTier(
    StoreProduct to, {
    required String fromProductId,
    required TierChange change,
    required String applicationUserName,
  }) async {
    buys.add(FakeBuy(to.id, applicationUserName,
        fromProductId: fromProductId, change: change));
    return true;
  }

  @override
  Future<void> restore() async {
    restoreCalls++;
    if (restorable.isNotEmpty) emit(restorable);
  }

  @override
  Future<void> complete(StorePurchase purchase) async =>
      completed.add(purchase);

  @override
  Future<List<StorePurchase>> unacknowledgedPastPurchases() async {
    pastPurchaseQueries++;
    return List.of(pastUnacknowledged);
  }

  Future<void> close() => _controller.close();
}

/// One purchase [FakeStorePurchases] was asked to start.
class FakeBuy {
  final String productId;
  final String applicationUserName;
  final String? fromProductId;
  final TierChange? change;

  const FakeBuy(this.productId, this.applicationUserName,
      {this.fromProductId, this.change});
}
