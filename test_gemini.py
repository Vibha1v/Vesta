import os
from google import genai
from dotenv import load_dotenv

load_dotenv()

g_key = os.getenv("GEMINI_API_KEY")
if not g_key:
    print("No GEMINI_API_KEY found")
    exit(1)

client = genai.Client(api_key=g_key)
try:
    response = client.models.generate_content(
        model="gemini-flash-latest",
        contents="Hello, say 'API is working'"
    )
    print(f"Response: {response.text}")
except Exception as e:
    print(f"Error: {e}")
