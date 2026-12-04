# Treatment timing and amounts

The stock reference for the treatment tests is Nightscout 15.0.6 at
[`9cd304f78a5c12401c9711cbd56d2a12eaca0632`](https://github.com/nightscout/cgm-remote-monitor/tree/9cd304f78a5c12401c9711cbd56d2a12eaca0632).

- The v1 response applies JavaScript `Number()` to carbs and insulin and JSON serializes non-finite
  numbers as `null`. Home Assistant uses the amounts served by v1, with zero and absence having
  the same effect on the last-treatment sensors and calendar. The v1 response leaves duration
  unchanged, so a numeric string can reach Home Assistant even when the published schema declares a
  number. [V1 treatment handler](https://github.com/nightscout/cgm-remote-monitor/blob/9cd304f78a5c12401c9711cbd56d2a12eaca0632/lib/api/treatments/index.js#L31-L79),
  [v1 schema](https://github.com/nightscout/cgm-remote-monitor/blob/9cd304f78a5c12401c9711cbd56d2a12eaca0632/lib/server/swagger.yaml)
- Stock runtime loading preserves an existing `mills` field and derives a start from `created_at`
  or `sysTime` when it is absent. Stock computes an end from minutes for temporary basal records
  in its profile functions. Its general runtime loader in this release only normalizes starts.
  [Runtime loading](https://github.com/nightscout/cgm-remote-monitor/blob/9cd304f78a5c12401c9711cbd56d2a12eaca0632/lib/data/ddata.js#L24-L50),
  [temporary basal end](https://github.com/nightscout/cgm-remote-monitor/blob/9cd304f78a5c12401c9711cbd56d2a12eaca0632/lib/profilefunctions.js#L216-L230)
- For its general event view, Home Assistant honors a valid explicit `endmills` and otherwise uses
  `durationInMilliseconds` when present and positive, or the minute value when that field is absent.
  It preserves the exact end when the millisecond field supplies more precision than the display
  duration in minutes. The reviewed general runtime rule appears in the later master source cited
  in the pull request. The stock tests compare shared behavior using the installed 15.0.6
  sources. A separate offline differential below checks the later runtime's exact ends.
  [Later runtime implementation](https://github.com/nightscout/cgm-remote-monitor/blob/c6a0d8ed65637bc90d3090e6e7a0f752041c57fd/lib/data/ddata.js#L29-L67)

Treatment read issues contain counts and field names. A warning includes a stable reference for
correlation and omits the raw field value and notes.

## Offline comparison with the later reviewed source

`tests_parity/test_treatment_calendar_later_runtime.py` sends synthetic rows through the shared
Home Assistant parser and Nightscout's later `processRawDataForRuntime` at
`c6a0d8ed65637bc90d3090e6e7a0f752041c57fd`. It checks both original starts and computed ends,
including minute strings, millisecond precedence, malformed and negative values, and explicit
`mills`. This comparison runs with Python and Node from checked-in fixtures. It uses no stock
server, container, or network request. The five-minute Home Assistant display width remains a
separate calendar presentation rule.

The [vendored Nightscout fixtures](../tests_parity/fixtures/treatment-runtime-c6a0d8e) retain the
upstream [GNU AGPL v3 license](../tests_parity/fixtures/treatment-runtime-c6a0d8e/LICENSE). The
upstream Git blob for `lib/data/ddata.js` is `6ac7cff3f8e3ddabeefe70bf319965ba4d47b15b`.
Its lines 29–71 are stored verbatim as `ddata-process.js`. The complete `lib/times.js` file has Git
blob `900155a8e477fde47fc683c35c8403f3d2f66662`. The Node harness verifies both fixture SHA-256s
before executing either one.

| Fixture | SHA-256 |
| --- | --- |
| `ddata-process.js` | `41dd1449e89f841725d98e299eba4ce2dffda8f4afad1a92f4e826aa7d4b4f33` |
| `times.js` | `db8b277889a623df9ab24e05fd70cddb3800b03d61b9287785978d1db83a34da` |
