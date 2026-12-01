import os
from dotenv import load_dotenv
from elevenlabs.client import ElevenLabs

load_dotenv()

api_key = os.getenv("ELEVENLABS_API_KEY")
voice_id = os.getenv("JESSICA_VOICE_ID")

client = ElevenLabs(api_key=api_key)

audio = client.text_to_speech.convert(
    voice_id=voice_id,
    model_id="eleven_flash_v2_5",  # Fast response model for testing
    text="Hey! Be honest with me—that outfit looks cute, or are we changing before we leave?",
    output_format="mp3_44100_128",  # Standard MP3 output format
)

with open("jessica_test.mp3", "wb") as f:
    for chunk in audio:
        f.write(chunk)

print("Saved jessica_test.mp3!")