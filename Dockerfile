# The base image is pinned by CI through BASE_TAG (see .base-app-tag);
# a bare `docker build` defaults to the python variant.
ARG BASE_TAG=python
FROM ghcr.io/tailucas/base-app:${BASE_TAG}
# production image: uv installs main dependencies only (ignore default dependency groups)
ENV UV_NO_DEFAULT_GROUPS=1
# for system/site packages
USER root
ARG DEBIAN_FRONTEND=noninteractive
# system setup
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        html-xml-utils \
        sqlite3 \
        wget \
    && rm -rf /var/lib/apt/lists/*
# generate correct locales
ARG LANG
ARG LANGUAGE
RUN locale-gen ${LANGUAGE} \
    && locale-gen ${LANG} \
    && update-locale \
    && locale -a
# cron jobs
RUN rm -f ./config/cron/base_job
# apply override
RUN "${APP_DIR}/app_setup.sh"
# add the project application
COPY app/__main__.py ./app/
# Python
COPY app ./app
COPY pyproject.toml uv.lock ./
RUN chown app:app uv.lock
# allow user to use dialout
RUN usermod -aG dialout app
# switch to run user now because uv does not use the environment to infer
USER app
RUN "${APP_DIR}/python_setup.sh"
# override configuration (frequent edits, cheap to invalidate)
COPY --chown=app:app config/app.conf ./config/app.conf
COPY --chown=app:app config/field_mappings.txt ./config/field_mappings.txt
# override entrypoint
COPY --chown=app:app app_entrypoint.sh .
CMD ["/opt/app/entrypoint.sh"]
