# Slurme

A fast terminal UI for Slurm: jobs in the queue, GPUs per node, job history, and the logs of current
and past jobs. Slurme is a curses port of [Slurman](https://github.com/ShenhanQian/slurman), itself
derived from [SlurmUI](https://github.com/SirWyver/slurmui). It runs on Python 3.8+ with nothing but
the standard library; `gpustat` is only needed for the per-job GPU view.

It shows your jobs about 0.15–0.4 s after starting, where Slurman takes 0.7–2.9 s.

## Install and run

From PyPI:

```shell
pip install slurme
slurme
```

For local development, install an editable copy from a clone:

```shell
git clone https://github.com/ShenhanQian/slurme.git
cd slurme
pip install -e .
slurme                  # or, without installing: python3 -m slurme (from the repository root)
```

Options:

- `-i SECONDS` refresh interval (default 10; 0 disables auto refresh)
- `-r RANGE` history range to load: `1 week` (default), `1 month`, `4 months`, `1 year`
- `-t THEME` colour theme: `dark` (default; Slurman's look) or `light` (the same, mirrored for light
  terminals); also read from `$SLURME_THEME`
- `-v` verbose: show every Slurm command in the message line

## Keys

| Key | Action |
| --- | --- |
| `Tab` / `Shift-Tab` | next / previous tab |
| `j` / `g` / `h` | Jobs / GPUs / History tab; pressed again, toggles its filter (running jobs, available nodes, completed jobs) |
| `J` | Jobs: my jobs or all users |
| `H` | History: cycle the time range |
| arrows, `PgUp` `PgDn`, `Home` `End` | move the cursor; left and right pick the column to sort by, which widens to show long values in full |
| `s` | sort by the column under the cursor (again: reverse) |
| `space` / `v` | select a job / invert the selection (selected rows are highlighted across the full width) |
| `d`, then `Enter` | cancel the selected job(s); `q` aborts |
| `l` | open the job's full log in `less` (`F` follows new output, `q` returns); on the Jobs and History tabs the box below the table already shows the end of the hovered job's log |
| `G` | `gpustat` on the job's nodes, shown in the box; `q` (or moving to another job) returns to the log |
| `S` | shell on the job's node (`srun --overlap --pty`) |
| `r` | refresh, and clear the message line |
| `T` | switch between the dark and light theme |
| `q` | back (from gpustat to the log, out of a selection or a delete); on the Jobs tab, quit (`Ctrl-C` quits anywhere) |

The footer lists the keys that work in the current view.

## How it works

Slurme reads three Slurm commands; check that they give sensible output on your cluster first:

- `squeue` for jobs in the queue
- `sinfo` for nodes and GPUs
- `sacct` for past jobs

Queries run in background threads, so the keys stay responsive while Slurm answers, and only the rows
that fit on screen are drawn. `slurme -i 0 -v` disables auto refresh and shows every command it runs
in the message line. Errors appear there too and are also written to `~/.slurme_error.log`.

On the Jobs and History tabs the box below the table shows the end of the hovered job's log, so moving
the cursor previews each job's output: for queued jobs its `StdOut` is found with `scontrol` in the
background and cached, for past jobs it comes with `sacct`'s row. When the table is short the box takes
the space below it; the GPUs tab has no box. The line above the footer always shows the latest message:
key hints, prompts such as the delete confirmation, results and errors.

## Differences from Slurman

- curses instead of Textual, and no pandas: no dependencies, much faster startup and table updates.
- Sorting is natural: durations by length, numbers by value (job IDs, priorities, `18/20`), empty
  values last.
- Empty fields show empty instead of `nan`, and spaces inside job names are kept.
- `q` on the Jobs tab quits; errors from `srun`/`scancel` go to the message line instead of the screen.
- No mouse support.
