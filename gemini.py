"""EVARA AI Companion Integration with Google Gemini.
Handles API communication, formatting, and errors."""
import os, sys
from dotenv import load_dotenv
load_dotenv()  # This ensures your .env file is read securely

from google import genai
from google.genai import types
from google.genai.errors import APIError

class AINotConfigured(Exception): 
    pass

class AIError(Exception):
    def __init__(self, msg, code=502):
        self.msg = msg
        self.code = code

def call_ai(system, messages):
    key = os.environ.get('GEMINI_API_KEY')
    if not key:
        raise AINotConfigured()
        
    try:
        client = genai.Client(api_key=key)
        model_name = os.environ.get('EVARA_AI_MODEL', 'gemini-2.5-flash')
        
        contents = []
        for msg in messages:
            role = 'model' if msg['role'] == 'assistant' else 'user'
            contents.append(types.Content(role=role, parts=[types.Part.from_text(text=msg['content'])]))
            
        config = types.GenerateContentConfig(
            system_instruction=system,
            max_output_tokens=700,
        )
        
        response = client.models.generate_content(
            model=model_name,
            contents=contents,
            config=config
        )
        return response.text.strip()
        
    except APIError as e:
        print(f'[EVARA AI] Gemini API Error: {e}', flush=True)
        msg = "The AI service returned an error. Check the terminal running app.py for details."
        if e.code in (401, 403):
            msg = 'The AI key was rejected. Check that GEMINI_API_KEY is copied correctly.'
        elif e.code == 404:
            msg = 'The AI model name was not found. Set EVARA_AI_MODEL to a model your account can use.'
        elif e.code == 429:
            msg = 'The AI service is busy, or the rate limit was reached. Please try again shortly.'
        raise AIError(msg, e.code if hasattr(e, 'code') else 502)
    except Exception as e:
        print(f'[EVARA AI] Could not reach Gemini: {e!r}', flush=True)
        raise AIError("I couldn't reach the AI service. Check your internet connection and try again.", 502)

if __name__ == '__main__':
    import app as A
    if not os.environ.get('GEMINI_API_KEY', '').strip():
        sys.exit('GEMINI_API_KEY was not found. Add it to your .env file (see the instructions), then run this again.')
    print('Key found (hidden). Testing the connection...')
    try:
        reply = call_ai(A.SYSTEM, [{'role': 'user', 'content': 'Reply with just the word: connected'}])
        print('1) Connection works. Gemini said:', reply[:60])
        sample = ("Here are symptoms for a MADE-UP person: headaches about 3 times a week, worse in the week before her period, "
                  "rated 4 out of 5, often after poor sleep. Help her prepare for a doctor visit: give 4 questions to ask and explain 2 medical terms. Do not diagnose.")
        print('\n2) A sample symptom-preparation answer from Gemini:\n')
        print(call_ai(A.SYSTEM, [{'role': 'user', 'content': sample}]))
        print('\nAll good. Model used:', os.environ.get('EVARA_AI_MODEL', 'gemini-2.5-flash'))
    except AIError as e:
        sys.exit('Gemini test failed: ' + e.msg)
