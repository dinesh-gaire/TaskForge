"""Submit N jobs to a running TaskForge API. Usage: python scripts/submit_jobs.py 200 send_email"""

import sys

import httpx

TENANT = "11111111-1111-1111-1111-111111111111"
PAYLOADS = {
    "send_email": lambda i: {"to": f"user{i}@example.com"},
    "generate_pdf": lambda i: {"pages": 3},
    "process_dataset": lambda i: {"rows": 200_000},
    "sleep": lambda i: {"seconds": 5},
    "echo": lambda i: {"i": i},
    "always_fail": lambda i: {},
}


def main() -> None:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    task = sys.argv[2] if len(sys.argv) > 2 else "echo"
    make_payload = PAYLOADS.get(task, lambda i: {})
    with httpx.Client(base_url="http://localhost:8000", headers={"X-Tenant-Id": TENANT}) as client:
        for i in range(count):
            response = client.post(
                "/api/v1/jobs", json={"task_name": task, "payload": make_payload(i)}
            )
            response.raise_for_status()
    print(f"submitted {count} '{task}' jobs")


if __name__ == "__main__":
    main()