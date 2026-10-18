/// Turns app-store purchases into calls to the server (#581, D13).
///
/// [PurchaseSync] listens to the store from app start, so a purchase an
/// earlier run left unfinished — the app was killed, or the server answered
/// 502 — is delivered again and re-sent. Each purchased or restored item goes
/// to the server's verify route for its store, and is completed with the
/// store only once the server has recorded it: an unfinished purchase is the
/// store's promise to deliver it again, and is what makes a failure
/// retryable.
///
/// Failures are left unfinished, kept for [PurchaseSync.retry], and reported
/// on [PurchaseSync.problem] for the plan screens. Purchases that arrive
/// while nobody is signed in wait for the next sign-in.
library;

import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';

import '../api/client.dart';
import 'billing_service.dart';
import 'store_purchases.dart';

/// The app's purchase sync, or null where the app sells through no store (web,
/// desktop). Mutable (not `final`) so tests can swap in one with a fake
/// store, like the `api` global.
PurchaseSync? purchaseSync;

/// Starts [purchaseSync] on iOS and Android. Call once, before `runApp`.
void startPurchaseSync() {
  if (kIsWeb) return;
  if (defaultTargetPlatform != TargetPlatform.iOS &&
      defaultTargetPlatform != TargetPlatform.android) {
    return;
  }
  purchaseSync = PurchaseSync(InAppStorePurchases.forPlatform())..start();
}

/// What went wrong with a purchase, for the UI to say.
enum PurchaseProblemKind {
  /// The purchase is tied to another TraxJourney account. It was completed:
  /// it will never succeed here, and an unfinished one would come back on
  /// every launch.
  ownedByOtherAccount,

  /// The server could not confirm it yet (offline, store unreachable, 5xx).
  /// It stays unfinished and is sent again.
  notConfirmed,

  /// The server refused it. It stays unfinished, so a later launch tries it
  /// again.
  refused,

  /// The store itself reported an error.
  store,
}

class PurchaseProblem {
  final PurchaseProblemKind kind;
  final String productId;
  final String message;

  const PurchaseProblem(this.kind, this.productId, this.message);
}

const String kOwnedByOtherAccountMessage =
    'This purchase belongs to another TraxJourney account.';
const String kNotConfirmedMessage =
    "Your purchase couldn't be confirmed yet. It will be tried again.";

class PurchaseSync {
  PurchaseSync(
    this.store, {
    BillingService Function()? billing,
    bool Function()? signedIn,
  })  : _billing = billing ?? BillingService.new,
        _signedIn = signedIn ?? (() => api.isAuthenticated);

  final StorePurchases store;

  /// Built per call, so it follows the `api` global when that is swapped.
  final BillingService Function() _billing;
  final bool Function() _signedIn;

  /// The last purchase problem, or null once a purchase went through.
  final ValueNotifier<PurchaseProblem?> problem = ValueNotifier(null);

  /// The account's billing state as the server answered the last purchase it
  /// recorded, for the plan screens to show without asking again.
  final ValueNotifier<BillingStatus?> status = ValueNotifier(null);

  /// Purchases not yet recorded by the server, by verification data.
  final Map<String, StorePurchase> _unsent = {};

  /// Purchases being sent right now, so one delivered twice (the stream and
  /// Play's start-up query, a restore) is sent once.
  final Set<String> _inFlight = {};

  StreamSubscription<List<StorePurchase>>? _subscription;
  bool _wasSignedIn = false;

  /// Listens to the store, and on Play re-sends the purchases it does not
  /// deliver again by itself.
  void start() {
    _subscription ??= store.purchaseStream.listen(
      (purchases) => unawaited(_handleAll(purchases)),
      onError: (Object e) => problem.value =
          PurchaseProblem(PurchaseProblemKind.store, '', e.toString()),
    );
    unawaited(resendUnacknowledged());
  }

  /// Sends every Play purchase still unacknowledged (D13). A Play purchase
  /// unacknowledged for three days is refunded, and Play does not replay it.
  Future<void> resendUnacknowledged() async {
    final List<StorePurchase> past;
    try {
      past = await store.unacknowledgedPastPurchases();
    } catch (e) {
      debugPrint('PurchaseSync: past purchases unavailable: $e');
      return;
    }
    await _handleAll(past);
  }

  /// Retries when [auth] reports a sign-in: purchases that arrived while
  /// nobody was signed in, or that failed, are sent to the new session.
  void followSignIn(Listenable auth) {
    _wasSignedIn = _signedIn();
    auth.addListener(() {
      final now = _signedIn();
      if (now && !_wasSignedIn) unawaited(retry());
      _wasSignedIn = now;
    });
  }

  /// Sends again every purchase the server has not recorded yet.
  Future<void> retry() =>
      Future.wait(_unsent.values.toList().map(_send)).then((_) {});

  /// Buys [product] for the account [account] describes, tied to it by its
  /// `store_account_token` (D7).
  Future<bool> buy(StoreProduct product, {required BillingStatus account}) =>
      store.buy(product, applicationUserName: _token(account));

  /// Moves the account's subscription to [fromProductId] onto [to] (D5).
  Future<bool> changeTier(
    StoreProduct to, {
    required String fromProductId,
    required TierChange change,
    required BillingStatus account,
  }) =>
      store.changeTier(
        to,
        fromProductId: fromProductId,
        change: change,
        applicationUserName: _token(account),
      );

  /// Restore purchases: the store delivers them again on the stream, and they
  /// are sent like new ones.
  Future<void> restore() => store.restore();

  void dispose() {
    _subscription?.cancel();
    _subscription = null;
    problem.dispose();
    status.dispose();
  }

  /// A purchase without the token would bind to whichever account sends it
  /// first, so none is started without one.
  String _token(BillingStatus account) {
    if (account.storeAccountToken.isEmpty) {
      throw StateError('No store account token: billing is off on the server.');
    }
    return account.storeAccountToken;
  }

  Future<void> _handleAll(List<StorePurchase> purchases) =>
      Future.wait(purchases.map(_handle)).then((_) {});

  Future<void> _handle(StorePurchase purchase) async {
    switch (purchase.status) {
      case StorePurchaseStatus.pending:
        // Delivered again once it resolves.
        return;
      case StorePurchaseStatus.canceled:
        if (purchase.needsCompletion) await _complete(purchase);
        return;
      case StorePurchaseStatus.error:
        problem.value = PurchaseProblem(PurchaseProblemKind.store,
            purchase.productId, purchase.errorMessage);
        if (purchase.needsCompletion) await _complete(purchase);
        return;
      case StorePurchaseStatus.purchased:
      case StorePurchaseStatus.restored:
        await _send(purchase);
    }
  }

  Future<void> _send(StorePurchase purchase) async {
    final key = purchase.verificationData;
    if (key.isEmpty || !_inFlight.add(key)) return;
    try {
      if (!_signedIn()) {
        _unsent[key] = purchase;
        return;
      }
      final billing = _billing();
      final BillingStatus recorded;
      try {
        recorded = store.store == kPlay
            ? await billing.verifyPlay(purchase.productId, key)
            : await billing.verifyAppStore(key);
      } on ApiException catch (e) {
        if (_isOwnedByOtherAccount(e)) {
          _unsent.remove(key);
          await _complete(purchase);
          problem.value = PurchaseProblem(PurchaseProblemKind.ownedByOtherAccount,
              purchase.productId, kOwnedByOtherAccountMessage);
          return;
        }
        _unsent[key] = purchase;
        problem.value = _isRefusal(e)
            ? PurchaseProblem(PurchaseProblemKind.refused, purchase.productId,
                _detail(e))
            : PurchaseProblem(PurchaseProblemKind.notConfirmed,
                purchase.productId, kNotConfirmedMessage);
        return;
      } catch (e) {
        // Offline, or a timeout: the server may never have seen it.
        _unsent[key] = purchase;
        problem.value = PurchaseProblem(PurchaseProblemKind.notConfirmed,
            purchase.productId, kNotConfirmedMessage);
        return;
      }
      _unsent.remove(key);
      await _complete(purchase);
      status.value = recorded;
      problem.value = null;
    } finally {
      _inFlight.remove(key);
    }
  }

  /// Completes [purchase] when the store waits for it. On Play the server has
  /// already acknowledged it, so a failure here costs nothing.
  Future<void> _complete(StorePurchase purchase) async {
    if (!purchase.needsCompletion) return;
    try {
      await store.complete(purchase);
    } catch (e) {
      debugPrint('PurchaseSync: completing ${purchase.productId} failed: $e');
    }
  }

  static bool _isOwnedByOtherAccount(ApiException e) =>
      e.statusCode == 409 && _code(e) == 'owned_by_other_account';

  /// A 4xx the server means: the payload is wrong, or this server takes no
  /// purchases from this store. A 401 is a session that ended, retried at the
  /// next sign-in rather than shown as a refusal.
  static bool _isRefusal(ApiException e) =>
      e.statusCode >= 400 && e.statusCode < 500 && e.statusCode != 401;

  static String? _code(ApiException e) {
    try {
      final body = jsonDecode(e.body);
      return body is Map ? body['code'] as String? : null;
    } catch (_) {
      return null;
    }
  }

  static String _detail(ApiException e) {
    try {
      final body = jsonDecode(e.body);
      final detail = body is Map ? body['detail'] : null;
      if (detail is String && detail.isNotEmpty) return detail;
    } catch (_) {
      // not JSON
    }
    return "Your purchase couldn't be confirmed.";
  }
}
