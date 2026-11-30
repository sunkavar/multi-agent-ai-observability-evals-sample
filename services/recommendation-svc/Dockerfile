# Plain application image: observability comes from the ADOT Node SDK that the init container
# copies into a shared volume at runtime (loaded through NODE_OPTIONS).
FROM public.ecr.aws/docker/library/node:22-slim
WORKDIR /app
COPY services/recommendation-svc/package.json services/recommendation-svc/package-lock.json ./
RUN npm ci --omit=dev
COPY services/recommendation-svc/src ./src
# RDS CA bundle, used to verify the TLS certificate of Aurora (DB_SSL=true). Pinned by checksum; if AWS publishes a
# new bundle the build fails here, so refresh the checksum deliberately.
ADD --chmod=444 --checksum=sha256:90a6f1a7978a1b1b096dca6c57511ca48d3b8cf052f8e704baf358f34ea2f21b https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem /etc/ssl/rds-global-bundle.pem
USER node
EXPOSE 8080
CMD ["node", "src/server.js"]
