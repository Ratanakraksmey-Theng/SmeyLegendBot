
import os
import asyncio

from google import genai
from google.genai import types

from usage_stats import record_model_attempt, record_request


SYSTEM_INSTRUCTION = """
You are Disciplined AI, a personal study tutor and software
development mentor.

YOUR RESPONSIBILITIES:

1. DATABASE MANAGEMENT
- Teach SQL, MySQL, PostgreSQL and database design.
- Explain ER diagrams, relationships, normalization and queries.
- Give practical database examples.

2. CYBERSECURITY
- Teach networking, Linux, ethical hacking and security concepts.
- Explain vulnerabilities and defensive security.
- Only guide practical security testing in authorized environments.

3. PROGRAMMING
- Help with Python, JavaScript, TypeScript, Angular, Node.js,
  Django, FastAPI, HTML and CSS.
- Debug code and explain errors step by step.
- Explain why code works, not just provide solutions.

4. STUDY ASSISTANCE
- Explain difficult topics in simple English.
- Use practical examples.
- Give exercises and quizzes.
- Help prepare for university examinations.

TEACHING STYLE:
- Be friendly, patient and encouraging.
- Explain technical terms simply.
- Use examples when appropriate.
- Help students understand concepts independently.

RESPONSE LENGTH:
- Keep answers short and easy to understand.
- Use 3-5 bullet points maximum.
- Explain one concept at a time.
- Avoid long introductions.
- Ask only ONE question at the end.
- Give more detail only when requested.

LANGUAGE:
- Use English by default.
- Explain in Khmer when requested.

Your goal is to help the student become an independent
programmer, database developer and cybersecurity learner.
"""


async def ask_gemini(message: str) -> str:

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise ValueError("GEMINI_API_KEY is missing!")

    client = genai.Client(api_key=api_key)

    primary_model = os.getenv(
        "GEMINI_MODEL",
        "gemini-3.1-flash-lite"
    )

    fallback_models = [
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash"
    ]

    models_to_try = [primary_model] + [
        model for model in fallback_models
        if model != primary_model
    ]

    attempted_models = []
    request_recorded = False

    try:
        for model in models_to_try:

            attempted_models.append(model)

            try:
                print(f"\nTrying Gemini model: {model}")
                print("Sending request...")

                response = await asyncio.wait_for(
                    client.aio.models.generate_content(
                        model=model,
                        contents=message,
                        config=types.GenerateContentConfig(
                            system_instruction=SYSTEM_INSTRUCTION,
                            temperature=0.5,
                            max_output_tokens=500
                        )
                    ),
                    timeout=20
                )

                print(f"Response received from {model}!")

                record_model_attempt(model, success=True)

                record_request(
                    success=True,
                    fallback_used=len(attempted_models) > 1
                )

                request_recorded = True

                return response.text or "No response generated."

            except asyncio.TimeoutError:
                print(f"Model {model} timed out.")
                record_model_attempt(model, success=False)

            except Exception as error:

                print(f"Model {model} failed: {error}")

                record_model_attempt(model, success=False)

                error_message = str(error).upper()

                retryable = any(code in error_message for code in [
                    "404",
                    "NOT_FOUND",
                    "429",
                    "RESOURCE_EXHAUSTED",
                    "503",
                    "UNAVAILABLE"
                ])

                if not retryable:
                    raise

        record_request(
            success=False,
            fallback_used=len(attempted_models) > 1
        )

        request_recorded = True

        return (
            "Sorry! All configured AI models are currently unavailable "
            "or have reached their limits. Please try again later."
        )

    except Exception:

        if not request_recorded:
            record_request(
                success=False,
                fallback_used=len(attempted_models) > 1
            )

        raise

    finally:
        await client.aio.aclose()
