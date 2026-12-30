# The commands of the how-to "Run workers on several hosts". The page shows the regions.
#
# Not an example the runner starts: it needs a second Compose project with a PostgreSQL and an
# object store that other machines can reach. Source it from the directory that holds
# workers-on-another-host.yaml as compose.yaml and workers-on-another-host.env, filled in, as
# .env, with a profile of an administrator in effect.

# docs:start start
docker compose up -d --wait
# docs:end start

# docs:start pipelines
docker compose --profile pipelines up -d --wait
# docs:end pipelines

# docs:start look
lakana worker list
# docs:end look

# docs:start logs
docker compose --profile pipelines logs --since 1h
# docs:end logs

# docs:start remove
docker compose --profile pipelines down
# docs:end remove
