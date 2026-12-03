import { getApiOrigin } from "../api-origin";
import ReplayDemo from "./replay-demo";

export default async function ReplayPage({ searchParams }: { searchParams: Promise<{ shift?: string }> }) {
  const { shift } = await searchParams;
  return <ReplayDemo key={shift ?? "list"} shift={shift} apiOrigin={await getApiOrigin()} />;
}
