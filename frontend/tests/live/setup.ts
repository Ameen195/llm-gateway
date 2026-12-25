import { API, call } from "./gateway";

export default async function setup() {
  const alive = await call("/livez").catch(() => null);
  if (alive?.status !== 200) {
    throw new Error(`No test gateway at ${API}. Start it: bash ../.github/scripts/test-gateway.sh up`);
  }
}
