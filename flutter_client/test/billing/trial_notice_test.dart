/// What the app says about a trial and about the pause (#718).
///
/// The notice is driven by `/me` alone: running, over plan, or nothing. Pumped
/// under the real app theme, like the other billing widgets.
library;

import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:traxjourney_client/src/billing/billing_service.dart';
import 'package:traxjourney_client/src/billing/trial_notice.dart';
import 'package:traxjourney_client/src/core/theme.dart';

final _endsAt = DateTime.utc(2030, 12, 21, 12).millisecondsSinceEpoch / 1000;

Map<String, dynamic> _me([Map<String, dynamic> extra = const {}]) => {
      'billing_enabled': true,
      'quotas_enforced': true,
      'plan': 'free',
      'status': 'none',
      ...extra,
    };

final _running = _me({
  'plan': 'tier_2',
  'trial': {'plan': 'tier_2', 'plan_name': 'Tier 2', 'ends_at': _endsAt},
  'trial_grants_plan': true,
  'subscribed_plan': 'free',
});

class _FakeBilling implements BillingService {
  Map<String, dynamic>? payload;
  int calls = 0;

  _FakeBilling(this.payload);

  @override
  Future<BillingStatus> status() async {
    calls++;
    final p = payload;
    if (p == null) throw Exception('offline');
    return BillingStatus.fromJson(p);
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

Future<void> _pump(WidgetTester tester, Widget child) async {
  await tester.pumpWidget(MaterialApp(
    theme: lightTheme,
    home: Scaffold(body: SingleChildScrollView(child: child)),
  ));
  await tester.pumpAndSettle();
}

Future<void> _show(WidgetTester tester, Map<String, dynamic> me,
        {VoidCallback? onSeePlans}) =>
    _pump(tester,
        TrialNotice(status: BillingStatus.fromJson(me), onSeePlans: onSeePlans));

void main() {
  group('running trial', () {
    testWidgets('names the plan and the day, and promises no charge',
        (tester) async {
      await _show(tester, _running);
      expect(
          find.text('Tier 2 is included until 21 December. '
              'Nothing is charged when it ends.'),
          findsOneWidget);
      expect(find.textContaining('Adding is paused'), findsNothing);
    });

    testWidgets('offers See plans when asked to', (tester) async {
      var opened = 0;
      await _show(tester, _running, onSeePlans: () => opened++);
      await tester.tap(find.text('See plans'));
      expect(opened, 1);
    });

    testWidgets('is not announced when a subscription already covers it',
        (tester) async {
      // trial_grants_plan false: the plan comes from what the account pays for.
      await _show(tester, {..._running, 'trial_grants_plan': false});
      expect(find.textContaining('included until'), findsNothing);
    });

    testWidgets('does not say "free trial" next to the plan', (tester) async {
      await _show(tester, _running);
      expect(find.textContaining('free trial'), findsNothing);
      expect(find.textContaining('Free trial'), findsNothing);
    });
  });

  group('over the plan', () {
    const head = 'Everything you have stays available. Adding is paused '
        'because this account holds more than your plan covers:';

    const tripHead = 'Adding to a trip longer than your plan covers is paused.';

    for (final (reason, line) in [
      ('projects', 'more trips than the plan includes'),
      ('storage', 'more photo storage than the plan includes'),
    ]) {
      testWidgets('says $reason in words', (tester) async {
        await _show(tester, _me({
          'over_plan': true,
          'over_plan_reasons': [reason],
        }));
        expect(find.text(head), findsOneWidget);
        expect(find.text('• $line'), findsOneWidget);
        expect(find.textContaining('• '), findsOneWidget);
      });
    }

    testWidgets('a trip-length-only reason is scoped to that trip',
        (tester) async {
      await _show(
          tester,
          _me({
            'over_plan': true,
            'over_plan_reasons': ['trip_days'],
          }),
          onSeePlans: () {});
      expect(find.text(tripHead), findsOneWidget);
      expect(find.text(head), findsNothing);
      expect(find.text('• a trip longer than the plan covers'), findsOneWidget);
      expect(find.text('See plans'), findsOneWidget);
    });

    testWidgets('trip length with another reason stays account-wide',
        (tester) async {
      await _show(tester, _me({
        'over_plan': true,
        'over_plan_reasons': ['projects', 'trip_days'],
      }));
      expect(find.text(head), findsOneWidget);
      expect(find.text(tripHead), findsNothing);
    });

    testWidgets('lists every reason, one line each', (tester) async {
      await _show(tester, _me({
        'over_plan': true,
        'over_plan_reasons': ['projects', 'storage', 'trip_days'],
      }));
      expect(find.textContaining('• '), findsNWidgets(3));
    });

    testWidgets('outranks a running trial', (tester) async {
      await _show(tester, {
        ..._running,
        'over_plan': true,
        'over_plan_reasons': ['projects'],
      });
      expect(find.text(head), findsOneWidget);
      expect(find.textContaining('included until'), findsNothing);
    });

    testWidgets('has the See plans action too', (tester) async {
      await _show(
          tester,
          _me({
            'over_plan': true,
            'over_plan_reasons': ['storage'],
          }),
          onSeePlans: () {});
      expect(find.text('See plans'), findsOneWidget);
    });
  });

  group('no notice', () {
    testWidgets('on a plain account', (tester) async {
      await _show(tester, _me());
      expect(find.byType(Container), findsNothing);
      expect(find.textContaining('included until'), findsNothing);
      expect(find.textContaining('Adding is paused'), findsNothing);
    });

    testWidgets('after the trial ended and the account fits its plan',
        (tester) async {
      await _show(tester, _me({'trial_ended_at': 1700000000}));
      expect(find.textContaining('Adding is paused'), findsNothing);
      expect(find.textContaining('included until'), findsNothing);
    });

    testWidgets('on a self-hosted server', (tester) async {
      await _show(tester, {'billing_enabled': false});
      expect(find.byType(Container), findsNothing);
    });
  });

  group('TrialNoticeSlot', () {
    testWidgets('reads /me and shows the notice', (tester) async {
      final billing = _FakeBilling(_running);
      await _pump(tester, TrialNoticeSlot(service: billing, onSeePlans: () {}));
      expect(billing.calls, 1);
      expect(find.textContaining('Tier 2 is included until 21 December'),
          findsOneWidget);
    });

    testWidgets('draws nothing when /me fails', (tester) async {
      await _pump(tester, TrialNoticeSlot(service: _FakeBilling(null)));
      expect(tester.takeException(), isNull);
      expect(find.byType(TrialNotice), findsNothing);
    });

    group('refresh', () {
      final over = _me({
        'over_plan': true,
        'over_plan_reasons': ['projects'],
      });
      final key = ValueNotifier<int?>(null);

      Future<void> pumpKeyed(WidgetTester tester, _FakeBilling billing) {
        key.value = 1;
        return tester.pumpWidget(MaterialApp(
          theme: lightTheme,
          home: Scaffold(
            body: ValueListenableBuilder<int?>(
              valueListenable: key,
              builder: (_, k, _) => TrialNoticeSlot(
                  service: billing, onSeePlans: () {}, refreshKey: k),
            ),
          ),
        ));
      }

      testWidgets('reads again when the key changes, and follows the status',
          (tester) async {
        final billing = _FakeBilling(over);
        await pumpKeyed(tester, billing);
        await tester.pumpAndSettle();
        expect(billing.calls, 1);
        expect(find.textContaining('Adding is paused'), findsOneWidget);

        billing.payload = _me();
        key.value = 0;
        await tester.pumpAndSettle();
        expect(billing.calls, 2);
        expect(find.textContaining('Adding is paused'), findsNothing);
      });

      testWidgets('no extra read while the key is unchanged or unknown',
          (tester) async {
        final billing = _FakeBilling(over);
        await pumpKeyed(tester, billing);
        await tester.pumpAndSettle();
        key.value = null; // loading
        await tester.pumpAndSettle();
        key.value = 1; // back to the value already known
        await tester.pumpAndSettle();
        expect(billing.calls, 1);
        expect(find.textContaining('Adding is paused'), findsOneWidget);
      });

      testWidgets('start-up: key null, then its first value, is one read',
          (tester) async {
        final billing = _FakeBilling(over);
        key.value = null;
        await tester.pumpWidget(MaterialApp(
          theme: lightTheme,
          home: Scaffold(
            body: ValueListenableBuilder<int?>(
              valueListenable: key,
              builder: (_, k, _) => TrialNoticeSlot(
                  service: billing, onSeePlans: () {}, refreshKey: k),
            ),
          ),
        ));
        await tester.pumpAndSettle();
        key.value = 3; // the list arrives
        await tester.pumpAndSettle();
        expect(billing.calls, 1);
        expect(find.textContaining('Adding is paused'), findsOneWidget);
      });

      testWidgets('keeps the old notice when the re-read fails',
          (tester) async {
        final billing = _FakeBilling(over);
        await pumpKeyed(tester, billing);
        await tester.pumpAndSettle();
        billing.payload = null;
        key.value = 2;
        await tester.pumpAndSettle();
        expect(billing.calls, 2);
        expect(find.textContaining('Adding is paused'), findsOneWidget);
      });
    });
  });
}
