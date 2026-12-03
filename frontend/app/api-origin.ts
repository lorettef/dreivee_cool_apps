import { headers } from "next/headers";

const publicFrontends: Readonly<Record<string, { apiOrigin: string; qrSrc: string }>> = {
  "prod2.drive-assist.ru": { apiOrigin: "https://api2.drive-assist.ru", qrSrc: "/drive-assist-prod2-qr.png" },
  "ru.drive-assist.ru": { apiOrigin: "https://api-ru.drive-assist.ru", qrSrc: "/drive-assist-ru-qr.png" },
};

export async function getFrontendRouting() {
  const host = (await headers()).get("x-drivee-public-host");
  if (host && Object.hasOwn(publicFrontends, host)) {
    return { ...publicFrontends[host], homeUrl: `https://${host}/` };
  }
  return {
    apiOrigin: process.env.NEXT_PUBLIC_API_ORIGIN ?? "",
    homeUrl: "https://drive-assist.ru/",
    qrSrc: "/drive-assist-qr.png",
  };
}

export async function getApiOrigin(): Promise<string> {
  return (await getFrontendRouting()).apiOrigin;
}
