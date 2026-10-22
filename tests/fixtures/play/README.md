# Google Play fixtures

`*.json` (except `rtdn_*`) are `purchases.subscriptionsv2` resources, shaped after
Google's reference for `SubscriptionPurchaseV2`; `rtdn_*.json` are the decoded
`data` of Real-time Developer Notifications. They are written by hand from the
documentation, not recorded from a live account: replace one with a real answer
(token and order ids redacted) when a sandbox purchase shows a difference.

Times are fixed around `2027-01-15T08:00:00Z` (unix 1800000000), the "now" the
tests read them at.
