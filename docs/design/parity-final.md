# The last parity run against the Python

The final comparison of the frozen Python body with the native build, run before
phase 8 removes the Python's test twins and `tests/test_rex_crew.py`
(docs/design/rust-port.md, sections 5.3 and 6). Kept as the record of where the two stood
when the Python stopped being tested.

- Tree: main at 745cd68 (0.4.5 + every command native: `REX_CREW_PORTED` names all 28).
- Run on 2026-12-15, macOS 27.2.1, Apple Silicon. Runner: python3 3.9.6; `/usr/bin/python3` is 3.9.6.
- Native build: `rust/install-native` in the same tree.
- Both runs: every scenario, the mixed runs (A writes, B reads, and the reverse) and the
  contention check, under the crew's test lock.
- Result: everything matched in both. Three scenarios stop comparing at a step that runs
  into a known difference (`tests/cli/known_differences.py`), as designed.

## 1. Frozen Python vs native (649 s)

`python3 tests/parity.py --b-native "<the 28 commands>"`: A is the stub with nothing native
(all Python), B the same stub with all 28 commands native.

```
A: {checkout}/bin/rex-crew with nothing native
B: {checkout}/bin/rex-crew with version whoami log config statusline mail brief peek set add remove init move send report install-rex status overview down restart up open projects cycle relay close recrew update native
ok   init_and_config (6 steps, 4 runs)
ok   repo_crew_and_move (5 steps, 4 runs)
ok   settings (9 steps, 4 runs)
ok   version (7 steps, 4 runs)
ok   statusline_crew_line (18 steps, 4 runs)
ok   statusline_claude (17 steps, 4 runs)
ok   overview (11 steps, 4 runs)
ok   close_projects (18 steps, 4 runs)
ok   brief_and_whoami (6 steps, 4 runs)
ok   mail_report_and_log (11 steps, 4 runs)
ok   send_through_the_fake (5 steps, 4 runs)
ok   messages_that_wait (18 steps, 4 runs)
ok   messages_over_files_changed_by_hand (30 steps, 4 runs)
ok   relay_over_the_outbox (14 steps, 4 runs)
ok   relay_over_outbox_files_of_another_shape (3 steps; allowed from step 2: relay-outbox-shape, 4 runs)
ok   status_and_statusline (9 steps, 4 runs)
ok   status_rows_and_what_it_learns (93 steps; allowed from step 40: status-recrew-pending-shape, 4 runs)
ok   up_from_a_shell (5 steps, 4 runs)
ok   up_layouts_and_a_second_tab (12 steps, 4 runs)
ok   cycle_round_the_tabs (16 steps, 4 runs)
ok   open_here_and_on_another_host (16 steps, 4 runs)
ok   peek_and_restart (4 steps, 4 runs)
ok   recrew_plans (9 steps; allowed from step 9: recrew-role-not-str, 4 runs)
ok   install_rex_round_trip (13 steps, 2 runs)
ok   update_a_checkout_and_other_hosts (12 steps, 4 runs)
ok   update_a_homebrew_install (7 steps, 4 runs)
ok   brief_notes (13 steps, 4 runs)
ok   mail_marks (22 steps, 4 runs)
ok   log_of_many_shapes (11 steps, 4 runs)
ok   projects_and_hosts (17 steps, 4 runs)
ok   peek_screens (12 steps, 4 runs)
ok   config_of_many_shapes (9 steps, 4 runs)
ok   init_of_many_kinds (18 steps, 4 runs)
ok   members_and_their_settings (25 steps, 4 runs)
ok   remove_and_close (5 steps, 4 runs)
ok   down_and_what_stays (7 steps, 4 runs)
ok   restart_of_every_kind (21 steps, 4 runs)
ok   values_that_arent_utf8 (20 steps, 4 runs)
ok   errors (6 steps, 4 runs)
ok   contention (8 of each side filing mail at once, reading it, then sending to one member)
parity: everything matched
```

## 2. The default Python vs /usr/bin/python3 (885 s)

`python3 tests/parity.py`: A is `bin/rex-crew` as a command, B is
`/usr/bin/python3 bin/rex-crew`. With every command in `REX_CREW_PORTED`, both sides run
native through the stub, so this run compares the stub's two entry paths.

```
A: {checkout}/bin/rex-crew
B: /usr/bin/python3:{checkout}/bin/rex-crew
ok   init_and_config (6 steps, 4 runs)
ok   repo_crew_and_move (5 steps, 4 runs)
ok   settings (9 steps, 4 runs)
ok   version (7 steps, 4 runs)
ok   statusline_crew_line (18 steps, 4 runs)
ok   statusline_claude (17 steps, 4 runs)
ok   overview (11 steps, 4 runs)
ok   close_projects (18 steps, 4 runs)
ok   brief_and_whoami (6 steps, 4 runs)
ok   mail_report_and_log (11 steps, 4 runs)
ok   send_through_the_fake (5 steps, 4 runs)
ok   messages_that_wait (18 steps, 4 runs)
ok   messages_over_files_changed_by_hand (30 steps, 4 runs)
ok   relay_over_the_outbox (14 steps, 4 runs)
ok   relay_over_outbox_files_of_another_shape (3 steps; allowed from step 2: relay-outbox-shape, 4 runs)
ok   status_and_statusline (9 steps, 4 runs)
ok   status_rows_and_what_it_learns (93 steps; allowed from step 40: status-recrew-pending-shape, 4 runs)
ok   up_from_a_shell (5 steps, 4 runs)
ok   up_layouts_and_a_second_tab (12 steps, 4 runs)
ok   cycle_round_the_tabs (16 steps, 4 runs)
ok   open_here_and_on_another_host (16 steps, 4 runs)
ok   peek_and_restart (4 steps, 4 runs)
ok   recrew_plans (9 steps; allowed from step 9: recrew-role-not-str, 4 runs)
ok   install_rex_round_trip (13 steps, 2 runs)
ok   update_a_checkout_and_other_hosts (12 steps, 4 runs)
ok   update_a_homebrew_install (7 steps, 4 runs)
ok   brief_notes (13 steps, 4 runs)
ok   mail_marks (22 steps, 4 runs)
ok   log_of_many_shapes (11 steps, 4 runs)
ok   projects_and_hosts (17 steps, 4 runs)
ok   peek_screens (12 steps, 4 runs)
ok   config_of_many_shapes (9 steps, 4 runs)
ok   init_of_many_kinds (18 steps, 4 runs)
ok   members_and_their_settings (25 steps, 4 runs)
ok   remove_and_close (5 steps, 4 runs)
ok   down_and_what_stays (7 steps, 4 runs)
ok   restart_of_every_kind (21 steps, 4 runs)
ok   values_that_arent_utf8 (20 steps, 4 runs)
ok   errors (6 steps, 4 runs)
ok   contention (8 of each side filing mail at once, reading it, then sending to one member)
parity: everything matched
```
