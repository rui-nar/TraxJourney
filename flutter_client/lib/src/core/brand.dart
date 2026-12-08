/// The product's name, in one place (issue #151).
///
/// Web and platform files that cannot import Dart (web/index.html,
/// web/manifest.json, the iOS Info.plist, desktop runners) spell it out by
/// hand; test/brand/no_legacy_brand_test.dart keeps them in step.
library;

/// Product name, as shown on the Android launcher and traxjourney.com.
const kAppName = 'TraxJourney';

/// The product's home address, as printed on exports (BRAND_MARK_PLAN D1).
/// `src/brand.py` SITE_HOST says the same.
const kSiteHost = 'traxjourney.com';

/// The line printed on exports a Free plan makes, and on others unless turned
/// off. `src/brand.py` BRAND_MARK says the same.
const kBrandMark = 'Made with $kAppName · $kSiteHost';

/// The landing page's two-tone wordmark: [kWordmarkLead] plain, then
/// [kWordmarkTail] in the gradient. Together they spell [kAppName]
/// (test/auth/welcome_screen_overflow_test.dart). Split in two, the old name
/// slipped past the rename guard (issue #473).
const kWordmarkLead = 'Trax';
const kWordmarkTail = 'Journey';

/// Where the source code lives. The app is AGPL-3.0: people using the hosted
/// service over a network must be offered the source, and Settings → About
/// links here for that. `tests/test_license.py` keeps it equal to the
/// server's `src/brand.py` REPO_URL.
const kRepoUrl = 'https://github.com/rui-nar/TraxJourney';

/// The licence text, on the default branch.
const kLicenseUrl = '$kRepoUrl/blob/main/LICENSE';

/// The app's platform identity: Android applicationId, iOS/macOS bundle id and
/// Linux application id. Map tile requests also name the app by it in their
/// User-Agent, as tile providers' usage policies ask.
const kAppPackageId = 'com.traxjourney.app';

/// The app's numeric Apple ID in App Store Connect (App Information, "Apple
/// ID"), which App Store links are built from. Empty until the app record
/// exists; the update-required screen then searches the App Store by name
/// instead (version_gate.dart, #634). Fill it in once, see docs/IOS.md, A2.
const kAppStoreId = '';
