# Field performance

The November 30 field tests used the custom RF3 station and an EBYTE peer. At **500 m line of sight**, both directions completed with matching file CRCs. The two receivers accepted all **80,492 DATA packets** across the two transfers. At **1 km**, two post-replacement files completed. At **2 km**, the stations exchanged packets, with no verified complete file.

## How often did the first attempt succeed?

A first-try acknowledgment counts DATA accepted before a recorded timeout, negative acknowledgment, or repair. A grouped ACK can confirm several packets at once. The available counters establish a lower and upper bound.

| Distance | Radio air rate | Distinct DATA packets | First-try ACKs, lower–upper bound | Lower bound |
| --- | ---: | ---: | ---: | ---: |
| 100 m | 1 Mb/s | 725 | 674–722 | 92.97% |
| 100 m | 2 Mb/s | 40,246 | 38,974–40,211 | 96.84% |
| 500 m | 1 Mb/s | 80,492 | 77,806–80,390 | 96.66% |
| 1 km | 1 Mb/s | 42,575 | 36,891–42,486 | 86.65% |

![Lower bound on first-try DATA acknowledgments by distance and air rate](images/ack-by-distance.png)

Across these seven measurable post-replacement runs, **at least 154,345 of 164,038 DATA packets (94.09%)** received a first-try acknowledgment. The 2 km trials fall outside this population. The rates in the table are radio settings. File goodput also includes headers, ACKs, repairs and storage time. [Download the aggregate counts as CSV](field-summary.csv)

## Transmit power

The Keysight marker reads **19.61 dBm near 2.400 GHz**. The team confirmed 3.60 dB of uncompensated cable loss between the antenna feed and analyzer. Adding that loss gives **23.21 dBm (209.4 mW)** at the feed, 3.21 dB above the 100 mW requirement. This is a carrier measurement for the measured setup.

![Keysight spectrum analyzer display used for the antenna-feed carrier measurement](images/feed-power.jpg)
