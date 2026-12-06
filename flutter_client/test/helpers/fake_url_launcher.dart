/// Records the URLs `url_launcher` is asked to open, instead of opening them.
library;

import 'package:flutter_test/flutter_test.dart';
import 'package:plugin_platform_interface/plugin_platform_interface.dart';
import 'package:url_launcher_platform_interface/link.dart';
import 'package:url_launcher_platform_interface/url_launcher_platform_interface.dart';

class FakeUrlLauncher extends Fake
    with MockPlatformInterfaceMixin
    implements UrlLauncherPlatform {
  /// Every URL passed to `launchUrl`, in order.
  final List<String> launched = [];

  /// URLs no app on the "device" takes: `launchUrl` records them and answers
  /// false, as the real plugin does.
  final Set<String> refused = {};

  @override
  LinkDelegate? get linkDelegate => null;

  @override
  Future<bool> canLaunch(String url) async => !refused.contains(url);

  @override
  Future<bool> launchUrl(String url, LaunchOptions options) async {
    launched.add(url);
    return !refused.contains(url);
  }
}

/// Installs a [FakeUrlLauncher] for the current test and restores the real
/// platform implementation afterwards.
FakeUrlLauncher installFakeUrlLauncher() {
  final previous = UrlLauncherPlatform.instance;
  final fake = FakeUrlLauncher();
  UrlLauncherPlatform.instance = fake;
  addTearDown(() => UrlLauncherPlatform.instance = previous);
  return fake;
}
