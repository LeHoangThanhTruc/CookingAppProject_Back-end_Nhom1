import os
from pathlib import Path
from dotenv import load_dotenv
from google import genai
from google.genai import types

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(dotenv_path=env_path)

api_key = os.getenv("GEMINI_API_KEY")
model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

if not api_key:
    raise RuntimeError("Chua cau hinh GEMINI_API_KEY")

with genai.Client(api_key=api_key) as client:
    response = client.models.generate_content(
        model=model,
        contents=(
            "Tôi có trứng, cà chua và hành lá. "
            "Hãy gợi ý 3 món ăn đơn giản."
        ),
        config=types.GenerateContentConfig(
            system_instruction=(
                "Bạn là Panda AI, trợ lý nấu ăn "
                "của ứng dụng Nấu Ăn Cùng Panda. "
                "Chỉ trả lời các câu hỏi liên quan "
                "đến nấu ăn và thực phẩm. "
                "Trả lời bằng tiếng Việt, "
                "ngắn gọn, dễ hiểu."
            )
        )
    )

    print("Model:", model)
    print("\nPanda AI:")
    print(response.text)