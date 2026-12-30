# The app of case c26: one page, built into the image, so that no public image can stand in for it.
# setup.sh passes the base image, pinned by digest in scenario.env.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
COPY index.html /www/index.html
USER 65534:65534
EXPOSE 8080
CMD ["httpd", "-f", "-p", "8080", "-h", "/www"]
