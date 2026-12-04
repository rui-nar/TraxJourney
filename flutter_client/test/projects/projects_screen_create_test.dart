// ProjectsScreen opens a trip by the id the server answered with, never the
// name the user typed (#681 D12), and shows why the list opened instead of a
// trip (#681 D5, D11).

import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:material_ui/material_ui.dart';
import 'package:provider/provider.dart';
import 'package:traxjourney_client/src/auth/auth_notifier.dart';
import 'package:traxjourney_client/src/auth/auth_service.dart';
import 'package:traxjourney_client/src/projects/projects_notifier.dart';
import 'package:traxjourney_client/src/projects/projects_screen.dart';
import 'package:traxjourney_client/src/projects/projects_service.dart';

class _FakeProjectsService extends ProjectsService {
  final created = <String>[];

  @override
  Future<List<Map<String, dynamic>>> list() async => [];

  @override
  Future<Map<String, dynamic>> create(String name) async {
    created.add(name);
    return {'trip_id': '0f3a9c', 'name': name, 'filename': '$name.traxj'};
  }
}

AuthNotifier _loggedInAuth() {
  final auth = AuthNotifier(AuthService());
  auth.updateUser({
    'id': 'user-1',
    'email': 'a@x.com',
    'display_name': 'A',
    'auth_provider': 'local',
  });
  return auth;
}

Widget _app(ProjectsNotifier notifier, {String initial = '/'}) {
  final router = GoRouter(initialLocation: initial, routes: [
    GoRoute(
      path: '/',
      builder: (_, state) => ProjectsScreen(
          notice: ProjectsNotice.parse(state.uri.queryParameters['notice'])),
    ),
    GoRoute(
      path: '/view',
      builder: (_, state) => Text('viewing ${state.uri.query}'),
    ),
  ]);
  return MultiProvider(
    providers: [
      ChangeNotifierProvider<AuthNotifier>.value(value: _loggedInAuth()),
      ChangeNotifierProvider<ProjectsNotifier>.value(value: notifier),
    ],
    child: MaterialApp.router(routerConfig: router),
  );
}

void main() {
  testWidgets('create opens the new trip by its returned id, not its name',
      (tester) async {
    final service = _FakeProjectsService();
    await tester.pumpWidget(_app(ProjectsNotifier(service)));
    await tester.pumpAndSettle();

    await tester.enterText(
        find.widgetWithText(TextField, 'Project name…'), 'Alps & Dolomites');
    await tester.testTextInput.receiveAction(TextInputAction.done);
    await tester.pumpAndSettle();

    expect(service.created, ['Alps & Dolomites']);
    expect(find.text('viewing trip=0f3a9c'), findsOneWidget);
  });

  testWidgets('create returns the trip, owned, addressed by its id',
      (tester) async {
    final notifier = ProjectsNotifier(_FakeProjectsService());
    final ref = await notifier.create('Alps');
    expect(ref?.id, '0f3a9c');
    expect(ref?.name, 'Alps');
    expect(ref?.isOwner, isTrue);
    expect(ref?.path(), '/api/projects/0f3a9c');
  });

  testWidgets('a notice in the URL is shown once the list opens',
      (tester) async {
    await tester.pumpWidget(_app(ProjectsNotifier(_FakeProjectsService()),
        initial: ProjectsNotice.tripUnavailable.location
            .replaceFirst('/projects', '/')));
    await tester.pumpAndSettle();

    expect(find.text('This trip is no longer available.'), findsOneWidget);
  });

  test('ProjectsNotice.parse reads the notice param, null otherwise', () {
    expect(ProjectsNotice.parse('stale-link'), ProjectsNotice.staleLink);
    expect(ProjectsNotice.parse('trip-unavailable'),
        ProjectsNotice.tripUnavailable);
    expect(ProjectsNotice.parse('bogus'), isNull);
    expect(ProjectsNotice.parse(null), isNull);
  });
}
