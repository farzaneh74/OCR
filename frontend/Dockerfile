# ── Stage 1: build ──────────────────────────────────────
FROM node:20-alpine AS builder

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm install

COPY . .
RUN npm run build

# ── Stage 2: what `vite preview` needs, and nothing else ─
# dist/ already holds every icon, component and style, so the build and test
# toolchain (several hundred MB, most of it icon packages) stays in stage 1.
# Only vite is installed here, at the version the lockfile pins; npm keeps the
# locked versions of vite's own dependencies and drops the rest of the tree.
FROM node:20-alpine AS runtime-deps

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm pkg delete dependencies devDependencies \
 && npm pkg set "dependencies.vite=$(node -p "require('./package-lock.json').packages['node_modules/vite'].version")" \
 && npm install --omit=dev --no-audit --no-fund

# ── Stage 3: serve ──────────────────────────────────────
# `npm run preview` (Vite's preview server, :3000): the bundle, the SPA
# fallback and gzip. No nginx in here — the `nginx` service in the compose
# files sits in front of this container and sends /api to the API itself
# (nginx.conf, in the deployment repository).
FROM node:20-alpine

WORKDIR /app

COPY package.json vite.config.ts ./
COPY --from=runtime-deps /app/node_modules ./node_modules
COPY --from=builder /app/dist ./dist

EXPOSE 3000
CMD ["npm", "run", "preview"]
