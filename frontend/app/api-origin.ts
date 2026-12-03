import { headers } from "next/headers";

const publicApiOrigins: Readonly<Record<string, string>> = {
  "prod2.drive-assist.ru": "https://api2.drive-assist.ru",
  "ru.drive-assist.ru": "https://api-ru.drive-assist.ru",
};

export async function getApiOrigin(): Promise<string> {
  const host = (await headers()).get("x-drivee-public-host");
  return (host && Object.hasOwn(publicApiOrigins, host) ? publicApiOrigins[host] : undefined)
    ?? process.env.NEXT_PUBLIC_API_ORIGIN
    ?? "";
}
