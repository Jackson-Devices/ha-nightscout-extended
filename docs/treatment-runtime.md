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
  in the pull request. It is distinct from the 15.0.6 runtime above. The tests compare shared
  behavior using the installed 15.0.6 sources and separately assert the Home Assistant projection.
  [Later runtime implementation](https://github.com/nightscout/cgm-remote-monitor/blob/c6a0d8ed65637bc90d3090e6e7a0f752041c57fd/lib/data/ddata.js#L29-L67)

Treatment read issues contain counts and field names. A warning includes a stable reference for
correlation and omits the raw field value and notes.
