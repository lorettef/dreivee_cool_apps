import { getApiOrigin } from "../api-origin";
import VoiceLab from "./voice-lab";

export default async function VoiceLabPage() {
  return <VoiceLab apiOrigin={await getApiOrigin()} />;
}
