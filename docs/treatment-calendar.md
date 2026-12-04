# Calendar range reads

Nightscout 15.0.6 loads 2.5 days to cover a two-day framed view. Home Assistant applies the same
12-hour margin to the range it is displaying, using the treatment collection's `created_at` field
for the server bounds. It then includes events whose start precedes the range end and whose end
follows the range start. Home Assistant shows a five-minute span for a treatment with no positive
event interval. [Stock loader](https://github.com/nightscout/cgm-remote-monitor/blob/9cd304f78a5c12401c9711cbd56d2a12eaca0632/lib/data/dataloader.js#L299-L324)

For legacy v1 range reads, the API request uses the published `find` and `count` parameters. Stock
sorts the matching rows by descending `created_at`. The integration repeats each page boundary
inclusively, retaining each distinct ID at that instant. It makes at most ten requests of up to
1,000 rows each. Repeated boundary rows count toward that budget. A full tenth page or an entire
page at one instant can leave completeness unproven, so the calendar reports an error.
[V1 query parameters](https://github.com/nightscout/cgm-remote-monitor/blob/9cd304f78a5c12401c9711cbd56d2a12eaca0632/lib/server/swagger.yaml#L391-L415),
[stock sort default](https://github.com/nightscout/cgm-remote-monitor/blob/9cd304f78a5c12401c9711cbd56d2a12eaca0632/lib/server/treatments.js#L105-L117)

The stock test uses the pinned loader to derive the query and a live, synthetic stock test site to
compare the returned event IDs. It tests Home Assistant's general event projection against its
own duration contract for shapes outside the shared 15.0.6 timing semantics.
