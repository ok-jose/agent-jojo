FROM node:20-alpine
RUN npm install -g pnpm@10.22.0
WORKDIR /app
COPY package.json pnpm-lock.yaml ./
RUN pnpm install
COPY . .
EXPOSE 5173 4000
CMD ["pnpm", "dev:full"]
