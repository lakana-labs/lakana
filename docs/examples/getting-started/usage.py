"""Print what each repository used in the last 30 days (needs an administrator's token)."""

# docs:start usage
import lakana

client = lakana.Client()
page = client.usage.list(by="repository")
print(page.since, page.until, "complete" if page.complete else "not complete")
for item in client.usage.iter(by="repository"):
    print(item.environment, item.repository, item.kind, item.worker_seconds)
# docs:end usage
