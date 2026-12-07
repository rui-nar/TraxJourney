/// The seam over the `in_app_purchase` plugin (#581): what crosses it from
/// the plugin's own types, and the Play specifics D5 and D13 fix.
library;

import 'package:flutter_test/flutter_test.dart';
import 'package:in_app_purchase_android/billing_client_wrappers.dart';
import 'package:in_app_purchase_android/in_app_purchase_android.dart';
import 'package:in_app_purchase_platform_interface/in_app_purchase_platform_interface.dart';
import 'package:traxjourney_client/src/billing/store_purchases.dart';

PurchaseWrapper _playPurchase({
  required bool acknowledged,
  PurchaseStateWrapper state = PurchaseStateWrapper.purchased,
}) =>
    PurchaseWrapper(
      orderId: 'GPA.0000-0000',
      packageName: 'com.traxjourney.app',
      purchaseTime: 0,
      purchaseToken: 'play-token',
      signature: '',
      products: const ['traxjourney.tier_1'],
      isAutoRenewing: true,
      originalJson: '{}',
      isAcknowledged: acknowledged,
      purchaseState: state,
    );

SubscriptionOfferDetailsWrapper _offer(String basePlan, {String? offerId}) =>
    SubscriptionOfferDetailsWrapper(
      basePlanId: basePlan,
      offerId: offerId,
      offerTags: const [],
      offerIdToken: '$basePlan/${offerId ?? '-'}',
      pricingPhases: const [
        PricingPhaseWrapper(
          billingCycleCount: 0,
          billingPeriod: 'P1M',
          formattedPrice: '€2.99',
          priceAmountMicros: 2990000,
          priceCurrencyCode: 'EUR',
          recurrenceMode: RecurrenceMode.infiniteRecurring,
        ),
      ],
    );

void main() {
  group('storePurchaseFrom', () {
    test('an iOS transaction carries its JWS and waits for completion', () {
      final details = PurchaseDetails(
        purchaseID: '2000000123',
        productID: 'traxjourney.tier_1.monthly',
        verificationData: PurchaseVerificationData(
          localVerificationData: '{}',
          serverVerificationData: 'header.payload.signature',
          source: 'app_store',
        ),
        transactionDate: '0',
        status: PurchaseStatus.purchased,
      )..pendingCompletePurchase = true;

      final purchase = storePurchaseFrom(details);

      expect(purchase.productId, 'traxjourney.tier_1.monthly');
      expect(purchase.status, StorePurchaseStatus.purchased);
      expect(purchase.verificationData, 'header.payload.signature');
      expect(purchase.needsCompletion, isTrue);
      expect(purchase.handle, same(details));
    });

    test('every plugin status maps', () {
      for (final (status, expected) in [
        (PurchaseStatus.pending, StorePurchaseStatus.pending),
        (PurchaseStatus.purchased, StorePurchaseStatus.purchased),
        (PurchaseStatus.restored, StorePurchaseStatus.restored),
        (PurchaseStatus.canceled, StorePurchaseStatus.canceled),
        (PurchaseStatus.error, StorePurchaseStatus.error),
      ]) {
        final details = PurchaseDetails(
          productID: 'p',
          verificationData: PurchaseVerificationData(
              localVerificationData: '', serverVerificationData: '', source: ''),
          transactionDate: null,
          status: status,
        );
        expect(storePurchaseFrom(details).status, expected);
      }
    });

    test('a Play purchase carries its token; acknowledged needs nothing', () {
      final unacknowledged = GooglePlayPurchaseDetails.fromPurchase(
          _playPurchase(acknowledged: false)).single;
      final acknowledged = GooglePlayPurchaseDetails.fromPurchase(
          _playPurchase(acknowledged: true)).single;

      expect(storePurchaseFrom(unacknowledged).verificationData, 'play-token');
      expect(storePurchaseFrom(unacknowledged).needsCompletion, isTrue);
      expect(storePurchaseFrom(acknowledged).needsCompletion, isFalse);
    });
  });

  group('isUnacknowledgedPlayPurchase', () {
    test('a paid purchase still waiting for its acknowledgement', () {
      final details = GooglePlayPurchaseDetails.fromPurchase(
          _playPurchase(acknowledged: false)).single;
      expect(isUnacknowledgedPlayPurchase(details), isTrue);
    });

    test('not once acknowledged', () {
      final details = GooglePlayPurchaseDetails.fromPurchase(
          _playPurchase(acknowledged: true)).single;
      expect(isUnacknowledgedPlayPurchase(details), isFalse);
    });

    test('not while the payment is pending', () {
      final details = GooglePlayPurchaseDetails.fromPurchase(_playPurchase(
              acknowledged: false, state: PurchaseStateWrapper.pending))
          .single;
      expect(isUnacknowledgedPlayPurchase(details), isFalse);
    });
  });

  test('playBasePlans keeps the monthly base plan without an offer', () {
    final details = GooglePlayProductDetails.fromProductDetails(
      ProductDetailsWrapper(
        description: '',
        name: 'Tier 1',
        productId: 'traxjourney.tier_1',
        productType: ProductType.subs,
        title: 'Tier 1',
        subscriptionOfferDetails: [
          _offer('monthly', offerId: 'intro'),
          _offer('monthly'),
          _offer('yearly'),
        ],
      ),
    );

    final kept = playBasePlans(details);

    expect(kept, hasLength(1));
    expect((kept.single as GooglePlayProductDetails).offerToken, 'monthly/-');
    expect(kept.single.price, '€2.99');
  });

  test('replacement modes: upgrade prorated now, downgrade at renewal', () {
    expect(replacementModeFor(TierChange.upgrade),
        ReplacementMode.chargeProratedPrice);
    expect(replacementModeFor(TierChange.downgrade), ReplacementMode.deferred);
  });

  group('FakeStorePurchases', () {
    test('sells only its catalogue and delivers a restore on the stream',
        () async {
      const product = StoreProduct(id: 'a', price: '€1');
      final store = FakeStorePurchases(catalogue: {'a': product})
        ..restorable = [
          const StorePurchase(
              productId: 'a',
              status: StorePurchaseStatus.restored,
              verificationData: 'jws'),
        ];
      addTearDown(store.close);

      expect(await store.products({'a', 'b'}), [product]);
      final delivered = store.purchaseStream.first;
      await store.restore();
      expect((await delivered).single.verificationData, 'jws');
    });
  });
}
