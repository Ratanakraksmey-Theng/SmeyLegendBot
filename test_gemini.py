
import asyncio
from dotenv import load_dotenv
from gemini_service import ask_gemini

load_dotenv()

async def main():
    response = await ask_gemini(
        "Hello! Introduce yourself as Disciplined AI."
    )
    print(response)

asyncio.run(main())