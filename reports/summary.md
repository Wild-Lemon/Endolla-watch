# Endolla status archive, summary as of 2026-12-21 13:00 UTC

- Archive span: 10.8 days since 2026-12-10, 2 successful polls, 0 failed.
- Ports in the latest state: 1420; by status: AVAILABLE 971, IN_USE 271, OUT_OF_ORDER 114, UNAVAILABLE 59, UNKNOWN 4, RESERVED 1.
- Abnormal now: 178 (12.5%).
- UNAVAILABLE ports whose sibling is IN_USE (power-sharing artefact): 41 of 59.
- Open OUT_OF_ORDER spells: 114; longer than 7 days: 104; longer than 30 days: 43; never reported: 10.
- Closed abnormal spells observed: 25; median length 4.6 h
- Whole-site events (>= 3 ports of one location within one minute): 23 (16 down, 7 up).
- Zombie candidates (AVAILABLE, unchanged >= 30 days): 110.
- Charging sessions started (AVAILABLE -> IN_USE seen): 126.

## Longest open OUT_OF_ORDER spells

| key | start | hours |
|---|---|---|
| 3755/11272/1 | 2024-07-15T07:46:39+00:00 | 21341.2 |
| 3755/11272/2 | 2024-07-15T07:46:39+00:00 | 21341.2 |
| 3772/11109/2 | 2024-07-25T10:07:39+00:00 | 21098.9 |
| 3772/11109/1 | 2024-07-25T10:07:39+00:00 | 21098.9 |
| 4535/13727/1 | 2025-04-14T11:39:17+00:00 | 14785.4 |
| 4535/13727/2 | 2025-04-14T11:39:17+00:00 | 14785.4 |
| 4535/13728/2 | 2025-04-14T11:39:27+00:00 | 14785.4 |
| 4535/13728/1 | 2025-04-14T11:39:27+00:00 | 14785.4 |
| 3824/17598/2 | 2026-02-03T06:50:26+00:00 | 7710.2 |
| 3824/17598/3 | 2026-02-03T06:50:26+00:00 | 7710.2 |
| 3824/17598/4 | 2026-02-03T06:50:26+00:00 | 7710.2 |
| 3824/17598/1 | 2026-02-03T06:50:26+00:00 | 7710.2 |
| 3752/11198/1 | 2026-02-13T03:40:46+00:00 | 7473.3 |
| 3752/11198/2 | 2026-02-13T03:40:46+00:00 | 7473.3 |
| 3821/18068/1 | 2026-06-26T13:59:48+00:00 | 4271.0 |

## Latest whole-site events

| minute | location | direction | ports | statuses |
|---|---|---|---|---|
| 2026-12-10 18:23:00+00:00 | 3795 | down | 3 | OUT_OF_ORDER |
| 2026-12-10 16:38:00+00:00 | 3818 | up | 3 | AVAILABLE |
| 2026-12-10 13:30:00+00:00 | 3726 | up | 4 | AVAILABLE |
| 2026-12-10 09:46:00+00:00 | 3826 | down | 3 | OUT_OF_ORDER |
| 2026-12-10 06:34:00+00:00 | 3726 | up | 4 | AVAILABLE |
| 2026-12-09 10:41:00+00:00 | 3847 | down | 3 | OUT_OF_ORDER |
| 2026-12-06 08:00:00+00:00 | 3717 | up | 8 | AVAILABLE |
| 2026-12-04 12:32:00+00:00 | 965990 | down | 13 | UNAVAILABLE |
| 2026-12-04 10:41:00+00:00 | 3744 | down | 5 | OUT_OF_ORDER |
| 2026-12-04 08:41:00+00:00 | 3720 | up | 3 | AVAILABLE |
| 2026-12-04 08:40:00+00:00 | 3720 | up | 4 | AVAILABLE |
| 2026-12-02 08:24:00+00:00 | 3840 | down | 3 | OUT_OF_ORDER |
| 2026-12-02 08:16:00+00:00 | 3820 | down | 3 | OUT_OF_ORDER |
| 2026-11-30 08:04:00+00:00 | 3842 | down | 3 | OUT_OF_ORDER |
| 2026-11-27 09:50:00+00:00 | 965990 | down | 10 | OUT_OF_ORDER |

Charts: abnormal_rate.png, failure_duration_hist.png, sessions_by_hour.png
