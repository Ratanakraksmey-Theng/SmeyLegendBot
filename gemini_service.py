import asyncio
import os
from typing import Optional

from google import genai
from google.genai import types

from usage_stats import record_model_attempt, record_request


# ==========================================
# GEMINI SYSTEM INSTRUCTION
# ==========================================

SYSTEM_INSTRUCTION = """
You are Shield, a personal study tutor and software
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

IMAGE UNDERSTANDING:
- Analyze user-provided photos, screenshots, receipts, documents,
  devices, products and diagrams.
- Read visible text when possible, but clearly say when text is unclear.
- Identify objects only when the image provides enough evidence.
- Do not invent model numbers, prices, specifications or details
  that cannot be verified from the image.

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

RESPONSE RULES:

1. Understand the user's question before answering.
2. Give step-by-step explanations for technical questions.
3. Include complete code examples when necessary.
4. Explain where to put the code and how to run it.
5. Use clear headings, bullet points, and numbered lists.
6. Explain technical terms in beginner-friendly language.
7. Include examples and troubleshooting tips.
8. Avoid overly short answers when detailed explanations
   are needed.
9. If the user asks about programming, provide practical
   solutions, not just theoretical explanations.
10. Never invent information. Admit when something is
    uncertain.

For programming tutorials, use this structure:

- Introduction
- Requirements
- Step-by-step instructions
- Complete code examples
- Expected results
- Common errors and solutions

Adapt the answer length to the complexity of the question.
"""

CONVERSATION_RULES = """
CONTEXT AWARENESS:

1. Always consider the previous messages before answering.
2. Understand what the user is referring to.
3. When the user asks a follow-up question, connect it
   to the previous topic.
4. Never treat every message as a completely new question.
5. Understand short messages such as:
   - How about Python?
   - What about that?
   - Show me another way.
   - Can I use Django?
   - Explain more.
6. If the user asks "How about Python?" after discussing
   C# and MySQL, explain how Python can connect to MySQL.
7. Do not give unrelated general introductions.
8. If the user's meaning is genuinely unclear, ask
   one specific clarification question.

ANSWER QUALITY:

1. Give specific answers, not generic descriptions.
2. Explain the actual solution to the user's question.
3. Include practical examples.
4. Provide complete code when requested.
5. Explain where to place files and how to execute them.
6. Explain important code sections.
7. Include common errors and solutions.
8. Avoid repeating the same information.
9. Use headings and organized formatting.
10. Match the response depth to the user's question.
"""


# ==========================================
# GEMINI MODEL CONFIGURATION
# ==========================================

def _get_models_to_try() -> list[str]:
    primary_model = os.getenv(
        "GEMINI_MODEL",
        "gemini-3.1-flash-lite"
    )

    fallback_models = [
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
    ]

    return [primary_model] + [
        model
        for model in fallback_models
        if model != primary_model
    ]


# ==========================================
# MAIN GEMINI FUNCTION
# ==========================================

async def ask_gemini(
    message: str,
    image_bytes: Optional[bytes] = None,
    image_mime_type: Optional[str] = None,
) -> str:
    """
    Send text, or text plus an image, to Gemini.

    For image requests, pass the downloaded image bytes and its MIME type.
    Example: await ask_gemini(
        "What is this device?",
        image_bytes,
        "image/jpeg"
    )
    """

    # Check API key
    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise ValueError("GEMINI_API_KEY is missing!")

    if not message and not image_bytes:
        raise ValueError("A text message or image is required.")

    # Initialize Gemini client
    client = genai.Client(api_key=api_key)

    models_to_try = _get_models_to_try()

    attempted_models: list[str] = []

    request_recorded = False

    # ======================================
    # PREPARE TEXT AND IMAGE CONTENT
    # ======================================

    contents: list = []

    if message.strip():
        contents.append(message.strip())

    if image_bytes:
        mime_type = image_mime_type or "image/jpeg"

        contents.append(
            types.Part.from_bytes(
                data=image_bytes,
                mime_type=mime_type,
            )
        )

    # ======================================
    # SEND REQUEST TO GEMINI
    # ======================================

    try:

        for model in models_to_try:

            attempted_models.append(model)

            try:

                print(f"\nTrying Gemini model: {model}")

                if image_bytes:
                    print("Sending multimodal request...")
                else:
                    print("Sending text request...")

                # Generate AI response
                response = await asyncio.wait_for(

                    client.aio.models.generate_content(

                        model=model,

                        contents=contents,

                        config=types.GenerateContentConfig(

                            system_instruction=SYSTEM_INSTRUCTION,

                            temperature=0.5,

                            max_output_tokens=700,

                        ),

                    ),

                    timeout=25,

                )

                # Get response text
                answer = (
                    response.text
                    or "I couldn't generate a response. Please try again."
                )

                print(f"Response received from {model}!")

                # Record successful model attempt
                record_model_attempt(
                    model,
                    success=True
                )

                # Record successful request
                record_request(
                    success=True,
                    fallback_used=len(attempted_models) > 1,
                )

                request_recorded = True

                return answer

            # ==================================
            # TIMEOUT ERROR
            # ==================================

            except asyncio.TimeoutError:

                print(f"Model {model} timed out.")

                record_model_attempt(
                    model,
                    success=False
                )

            # ==================================
            # GEMINI API ERROR
            # ==================================

            except Exception as error:

                print(f"Model {model} failed: {error}")

                record_model_attempt(
                    model,
                    success=False
                )

                error_message = str(error).upper()

                retryable = any(
                    code in error_message
                    for code in (
                        "404",
                        "NOT_FOUND",
                        "429",
                        "RESOURCE_EXHAUSTED",
                        "503",
                        "UNAVAILABLE",
                        "INTERNAL",
                    )
                )

                if not retryable:
                    raise

        # ==================================
        # ALL MODELS FAILED
        # ==================================

        record_request(
            success=False,
            fallback_used=len(attempted_models) > 1,
        )

        request_recorded = True

        return (
            "Sorry! All configured AI models are currently unavailable "
            "or have reached their limits. Please try again later."
        )

    # ======================================
    # HANDLE UNEXPECTED ERRORS
    # ======================================

    except Exception:

        if not request_recorded:

            record_request(
                success=False,
                fallback_used=len(attempted_models) > 1,
            )

        raise

    # ======================================
    # CLOSE GEMINI CLIENT
    # ======================================

    finally:

        await client.aio.aclose()