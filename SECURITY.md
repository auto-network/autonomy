# Security vulnerabilities

Please report security vulnerabilities privately through GitHub, using "Report
a vulnerability" on the Security page of [our
repository](https://github.com/auto-network/autonomy/security). Do not open a
public issue, because it would expose other users before a fix is available.

Describe the problem, the steps to reproduce it, and what an attacker could do
with it. Test only with your own installation and your own data.

Say which version you run. This shows it:

```bash
docker exec -u autonomy autonomy-dashboard-1 git -C /app log -1 --format='%h %cs'
```

We strive to respond immediately to every genuine report, and we respect the work
that goes into it. We cannot offer a bounty at this time. We will thank you
publicly for your contribution, if you agree.

**Which versions get repairs:** only the newest release, and the code on `master`.

**What we know and don't count as a weakness:** Autonomy controls Docker, and
with it the whole computer. Whoever may use your dashboard, or an assistant you
gave wide permissions, can do a great deal.
