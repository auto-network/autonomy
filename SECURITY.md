# Reporting a weakness

If you find a way to get at somebody's data, their keys or their computer
through Autonomy, please tell us before you tell the public.

On GitHub, open the **Security** tab of this repository and choose **Report a
vulnerability**. Only the maintainers see it.

Say what you did, what happened, and which version you run. This shows it:

```bash
docker exec -u autonomy autonomy-dashboard-1 git -C /app log -1 --format='%h %cs'
```

Please don't try it on machines that aren't yours.

We answer as soon as we can; there is no team on duty and no reward. We tell
you when it is repaired, and name you in the release notes if you like.

**Which versions are looked after:** the newest release, and the code on
`master`.

**What we know and don't count as a weakness:** Autonomy controls Docker, and
with it the whole computer. Whoever may use your dashboard, or an assistant you
gave wide permissions, can do a great deal. Getting out of an assistant's
container without that is one.
