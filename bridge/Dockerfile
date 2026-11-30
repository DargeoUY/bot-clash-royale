FROM node:22-bookworm-slim
WORKDIR /app
RUN apt-get update && apt-get install --no-install-recommends -y git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -m 0700 -o node -g node /app/data/whatsapp
COPY package*.json ./
RUN npm ci --omit=dev --no-audit --no-fund
COPY index.mjs whatsapp_input.mjs managed_group.mjs ./
USER node
CMD ["npm","start"]
