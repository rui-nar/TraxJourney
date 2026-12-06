// #681 reviews R2-3, R3-3: an import screen is opened by URL, so its own ref
// knows only the trip id (D9b). The reload after an import must not hand
// ProjectNotifier.load() that unknown ref when the notifier already holds
// the trip with its owner and role known: load() adopts the ref it is given
// at once, so the owner would lose manage rights — renaming, sharing,
// members — until /meta answered, and the settings screen would flicker
// read-only.

import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:material_ui/material_ui.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/projects/strava_import_notifier.dart';
import 'package:traxjourney_client/src/projects/strava_import_screen.dart';

/// Answers /meta for the trip — held back by [gate] when set, so the test
/// can look at the notifier while the reload is in flight.
class _GatedProjectService extends ProjectService {
  Completer<void>? gate;

  @override
  Future<Map<String, dynamic>> getDetailsMeta(ProjectRef ref) async {
    await gate?.future;
    return {
      'name': 'Alps',
      'caller_role': 'owner',
      'activities': <dynamic>[],
      'items': <dynamic>[],
      'people': <dynamic>[],
      'groups': <dynamic>[],
    };
  }

  @override
  Future<Map<String, dynamic>> getLowResGeo(ProjectRef ref) async =>
      {'type': 'FeatureCollection', 'features': <dynamic>[]};

  @override
  Future<Map<String, dynamic>> getGeo(ProjectRef ref,
          {bool bypassCache = false}) async =>
      {'type': 'FeatureCollection', 'features': <dynamic>[]};

  @override
  Future<Map<String, dynamic>> getDetails(ProjectRef ref,
          {bool bypassCache = false}) async =>
      getDetailsMeta(ref);
}

class _TestProjectNotifier extends ProjectNotifier {
  _TestProjectNotifier(super.service);

  final loadedWith = <ProjectRef>[];

  @override
  bool get loadOwnerExtras => false;

  @override
  Future<void> load(ProjectRef ref) {
    loadedWith.add(ref);
    return super.load(ref);
  }
}

/// One new activity selected; adding it succeeds without a server.
class _OneActivityStrava extends StravaImportNotifier {
  _OneActivityStrava() {
    newCount = 1;
  }

  @override
  Future<int> addSelected(ProjectRef ref) async => 1;
}

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  testWidgets(
      'after a Strava import on an own trip, the reload keeps the owner role: '
      'canManageTrip stays true throughout', (tester) async {
    final service = _GatedProjectService();
    final notifier = _TestProjectNotifier(service);
    // Opened from the list: owner and role known.
    await notifier
        .load(const ProjectRef(id: 'abc', name: 'Alps', ownerId: 1, role: 'owner'));
    expect(notifier.canManageTrip, isTrue);

    final seen = <bool>[];
    notifier.addListener(() => seen.add(notifier.canManageTrip));

    final router = GoRouter(initialLocation: '/app', routes: [
      GoRoute(
        path: '/app',
        builder: (_, _) => const Scaffold(body: Text('trip')),
        routes: [
          GoRoute(
            path: 'strava-import',
            builder: (_, state) => ChangeNotifierProvider<StravaImportNotifier>(
              create: (_) => _OneActivityStrava(),
              child: StravaImportScreen(
                  tripId: state.uri.queryParameters['trip'] ?? ''),
            ),
          ),
        ],
      ),
    ]);
    await tester.pumpWidget(ChangeNotifierProvider<ProjectNotifier>.value(
      value: notifier,
      child: MaterialApp.router(routerConfig: router),
    ));
    router.push('/app/strava-import?trip=abc');
    await tester.pumpAndSettle();

    service.gate = Completer<void>();
    await tester.tap(find.text('Add 1 to project'));
    await tester.pump();

    // The reload is in flight, with the known ref.
    expect(notifier.isLoading, isTrue);
    expect(notifier.loadedWith.last.role, 'owner');
    expect(notifier.canManageTrip, isTrue);

    service.gate!.complete();
    await tester.pumpAndSettle();

    expect(notifier.isLoading, isFalse);
    expect(notifier.canManageTrip, isTrue);
    expect(seen, isNotEmpty);
    expect(seen, everyElement(isTrue));
  });

  test('the same reload with the URL-built ref would lose the role', () async {
    final service = _GatedProjectService();
    final notifier = _TestProjectNotifier(service);
    await notifier
        .load(const ProjectRef(id: 'abc', name: 'Alps', ownerId: 1, role: 'owner'));

    service.gate = Completer<void>();
    final reload = notifier.load(const ProjectRef.fromUrl('abc'));
    expect(notifier.canManageTrip, isFalse);
    service.gate!.complete();
    await reload;
  });

  test('ProjectRef.orKnown hands the reload the known ref', () {
    const known = ProjectRef(id: 'abc', name: 'Alps', ownerId: 1, role: 'owner');
    expect(const ProjectRef.fromUrl('abc').orKnown(known).canManageTrip, isTrue);
  });
}
