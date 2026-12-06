"""Slurm queries and parsing: squeue (jobs), sinfo (GPUs per node) and sacct (history)."""
import re
import subprocess
from datetime import datetime, timedelta

HISTORY_RANGES = {"1 week": 7, "1 month": 30, "4 months": 120, "1 year": 365}
MISSING = ("", "N/A", "None", "nan", "(null)")  # always sorted last, in either direction
DURATION = re.compile(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)")  # Slurm times: [D-][HH:]MM:SS


def run(cmd):
    return subprocess.check_output(cmd, text=True)


def get_squeue(only_mine=True, only_running=False, run=run):
    fields = [
        "JOBID:18",
        "USERNAME:10",
        "PRIORITY:8",
        "PARTITION:80",
        "NAME:200",
        "STATE:8",
        "TimeUsed:10",
        "StartTime:30",
        "TimeLimit:15",
        "tres-alloc:100",
        "ReasonList:100",
    ]
    cmd = ["squeue", f"--Format={'|,'.join(fields)}", "-S", "T"]
    if only_mine:
        cmd.append("--me")
    if only_running:
        cmd.append("--state=RUNNING")
    columns, rows = parse_table(run(cmd), sep="|")
    if rows:
        width = max(len(row["TIME"]) for row in rows)  # right-align the elapsed time
        for row in rows:
            row["TIME"] = row["TIME"].rjust(width)
            row["START_TIME"] = simplify_start_time(row["START_TIME"])
    return columns, rows


def get_sinfo(run=run):
    fields = [
        "Partition:25",
        "NodeHost",
        "Gres:500",
        "GresUsed:500",
        "StateCompact",
        "FreeMem",
        "Memory",
        "CPUsState",
        "Features:200",
    ]
    _, table = parse_table(run(["sinfo", "-O", ",".join(fields)]), sep=None)

    records, hosts = [], set()
    for row in table:
        if row["GRES"] == "(null)":
            continue
        device, ngpus = parse_gres(row["GRES"])
        gpu_avail_idx = parse_gres_used(row["GRES_USED"], ngpus) if row["STATE"] in ["mix", "idle", "alloc"] else []
        _, ncpus_avail, _, ncpus_total = row["CPUS(A/I/O/T)"].split("/")
        host_info = {
            "Partition": row["PARTITION"],
            "Host": row["HOSTNAMES"],
            "Device": str(device),
            "State": row["STATE"],
            "Mem (GB)": f"{mem_gb(row['FREE_MEM'])}/{mem_gb(row['MEMORY'])}",
            "CPUs": f"{ncpus_avail}/{ncpus_total}",
            "GPUs (Total)": ngpus,
            "GPUs (Avail)": len(gpu_avail_idx),
            "GPUs": f"{len(gpu_avail_idx)}/{ngpus}",
            "GPUs (Avail IDX)": f"[{','.join(map(str, gpu_avail_idx))}]",
        }
        # named features ("name:value") get their own column
        unnamed_features = []
        for feature in row["AVAIL_FEATURES"].split(","):
            name, sep, value = feature.partition(":")
            if sep:
                host_info[name] = value
            else:
                unnamed_features.append(feature)
        host_info["Feature"] = ",".join(unnamed_features)
        if host_info["Host"] not in hosts:  # a node listed in several partitions appears once
            hosts.add(host_info["Host"])
            records.append(host_info)

    # columns in order of first appearance; a node without a named feature shows it empty
    columns = list(dict.fromkeys(key for record in records for key in record))
    for record in records:
        for column in columns:
            record.setdefault(column, "")
    return columns, records


def get_sacct(history_range="1 week", endtime="now", run=run):
    days = HISTORY_RANGES.get(history_range)
    starttime = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d") if days else "2024-11-26"
    fields = "JobID,JobName,State,Start,Elapsed,NodeList,AllocTRES,Partition,StdOut"
    output = run(["sacct", f"--format={fields}", "-P", "-X", f"--starttime={starttime}", f"--endtime={endtime}"])
    return parse_table(output, sep="|")


def query(table, options, run=run):
    """Rows for one tab: returns (columns, rows as dicts, stats)."""
    if table == "job":
        columns, rows = get_squeue(options["only_my_jobs"], options["only_running_jobs"], run=run)
        stats = {"njobs": len(rows), "njobs_running": sum(row["STATE"] == "RUNNING" for row in rows)}
    elif table == "node":
        columns, rows = get_sinfo(run=run)
        stats = {"ngpus": sum(row["GPUs (Total)"] for row in rows),
                 "ngpus_avail": sum(row["GPUs (Avail)"] for row in rows)}
        if options["only_available_nodes"]:
            rows = [row for row in rows if row["GPUs (Avail)"] > 0]
        columns = [c for c in columns if c not in ("GPUs (Total)", "GPUs (Avail)")]  # hide for simplicity
    else:
        columns, rows = get_sacct(options["history_range"], run=run)
        stats = {"nhistory": len(rows)}
        if options["only_completed_history"]:
            rows = [row for row in rows if row["State"] == "COMPLETED"]
        stats["nhistory_completed"] = len(rows)
    return columns, rows, stats


def log_path(job_id, from_history, run=run):
    """Where a job writes its standard output."""
    if from_history:
        output = run(["sacct", "-j", job_id, "--format=StdOut", "-P"])
        return output.split("\n")[1].strip().replace("%j", job_id)
    match = re.search(r"StdOut=(\S+)", run(["scontrol", "show", "job", job_id]))
    if not match:
        raise RuntimeError(f"StdOut not found for job {job_id}")
    return match.group(1)


def parse_table(text, sep="|"):
    """Parse command output with a header line into (columns, rows as dicts of stripped strings).

    `sep=None` splits on runs of whitespace. A trailing separator on every line does not create an
    extra column.
    """
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return [], []
    split = (lambda line: line.split()) if sep is None else (lambda line: [f.strip() for f in line.split(sep)])
    columns = split(lines[0])
    while columns and columns[-1] == "":
        columns.pop()
    rows = []
    for line in lines[1:]:
        values = split(line)
        values += [""] * (len(columns) - len(values))
        rows.append(dict(zip(columns, values)))
    return columns, rows


def sort_key(value):
    """Durations by length, numbers by value (job IDs, priorities, '18/20'), then text; numbers first."""
    text = str(value).strip()
    duration = DURATION.fullmatch(text)
    if duration:
        days, hours, minutes, seconds = (int(g or 0) for g in duration.groups())
        return (0, ((days * 24 + hours) * 60 + minutes) * 60 + seconds, text)
    try:
        return (0, float(text), text)
    except ValueError:
        pass
    match = re.match(r"\d+(\.\d+)?", text)
    return (0, float(match.group()), text) if match else (1, 0.0, text)


def sort_rows(rows, column, ascending):
    """Sort rows (dicts, or lists with an integer `column`); values in MISSING go last either way."""
    present = [row for row in rows if str(row[column]).strip() not in MISSING]
    missing = [row for row in rows if str(row[column]).strip() in MISSING]
    return sorted(present, key=lambda row: sort_key(row[column]), reverse=not ascending) + missing


def parse_gres(gres_str):
    match = re.match(r"([^:]+)(?::([^:()]+))?:([^:(,]+)(?:\(S:([^)]+)\))?", gres_str)
    if not match:
        raise ValueError(f"Error parsing gres: {gres_str}")
    _, device, ngpus, _ = match.groups()
    return device, int(ngpus)


def parse_gres_used(gres_used_str, num_total):
    """Return the indices of the GPUs that are not in use."""
    match = re.match(r"([^:]+)(?::([^:]+))?:([^:(,]+)(?:\(IDX:([^)]+)\))?", gres_used_str)
    if not match:
        raise ValueError(f"Error parsing gres_used: {gres_used_str}")
    _, _, ngpus_used, alloc_str = match.groups()
    gpu_used_idx = set()
    if alloc_str:
        for gpu_ids in alloc_str.split(","):
            if gpu_ids == "N/A":
                continue
            start, _, end = gpu_ids.partition("-")
            gpu_used_idx.update(range(int(start), int(end or start) + 1))
        assert int(ngpus_used) == len(gpu_used_idx), \
            f"Number of used GPUs {ngpus_used} does not match parsed indices {gpu_used_idx} in gres_used: {gres_used_str}"
    return [idx for idx in range(num_total) if idx not in gpu_used_idx]


def mem_gb(mem_mb):
    try:
        return int(mem_mb) // 1024
    except (TypeError, ValueError):
        return mem_mb


def simplify_start_time(start_time):
    """Remove the year from a start time"""
    try:
        return datetime.strptime(start_time, "%Y-%m-%dT%H:%M:%S").strftime("%m-%d %H:%M")
    except (TypeError, ValueError):
        return start_time
