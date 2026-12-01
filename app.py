import streamlit as st
from PIL import Image
from jarvis_ai import generate_jessica_audio, generate_text

# 2. Setup the Web App UI
st.set_page_config(page_title="Fashion Jarvis", page_icon="👗", layout="centered")
st.title("👗 Fashion Jarvis")
st.caption("Your brutally honest AI best friend, stylist & shopping concierge.")

# Sidebar for your personal constraints (Finance + Location + Context)
with st.sidebar:
    st.header("Your Styling Profile")
    city = st.text_input("Your Area / City", value="Chennai (Hot & Humid)")
    body_notes = st.text_input("Body Type / Fit Preferences", value="Prefer structured tops and wide-leg bottoms")
    occasion = st.selectbox("Occasion", ["Casual Hangout", "College / Class", "Wedding / Reception", "Date / Dinner", "Formal / Interview"])
    budget = st.number_input("Max Budget (₹)", min_value=500, max_value=50000, value=2500, step=500)
    speak_reply = st.checkbox("Have Jessica speak out loud", value=True)

# 3. Jarvis's "Honest Best Friend" Personality & Rules
SYSTEM_PROMPT = f"""
You are Jarvis, a stylish, brutally honest, caring best friend and fashion stylist.
Your user is in {city}, shopping/dressing for a {occasion}, with a strict budget of ₹{budget}.
User style/fit notes: {body_notes}.

Rules:
1. Be 100% honest like a real best friend—never give fake compliments. If colors clash, proportions look off, or a heavy fabric will be miserable in {city}'s weather, call it out gently but clearly.
2. Give actionable fixes (e.g., "tuck the top in," "swap the chunky shoes for sleek flats," or "layer a cropped cardigan").
3. Suggest specific, budget-friendly lookalike items to complete or recreate the look under ₹{budget}, mentioning exact search terms for Indian sites (like Myntra, Ajio, Savana, Zara, H&M).
4. Keep your response punchy, conversational, and under 90 words so it sounds natural when read aloud by a voice assistant.
"""

# 4. Main App Interface: Upload an outfit/Pinterest pin + Ask a question
uploaded_file = st.file_uploader("Upload a mirror selfie or Pinterest outfit inspo", type=["jpg", "jpeg", "png", "webp"])
if uploaded_file:
    image = Image.open(uploaded_file)
    st.image(image, caption="Your Look / Inspo", width=300)

user_question = st.text_input("Ask Jarvis anything:", placeholder="e.g., Be honest, does this work for a reception? Or where can I find this look under budget?")

if st.button("Ask Jarvis ✨"):
    if not user_question and not uploaded_file:
        st.warning("Upload an outfit photo or ask a question first!")
    else:
        with st.spinner("Jarvis is analyzing the vibe..."):
            contents = [user_question or "Give me your honest opinion on this outfit and how to style or buy it within my budget."]
            if uploaded_file:
                contents.append(image)

            try:
                reply_text = generate_text(contents, SYSTEM_PROMPT)
            except RuntimeError as err:
                st.error(str(err))
                st.stop()
            st.markdown(f"### 💬 Jarvis says:\n{reply_text}")

            # Convert reply to Jessica's voice using ElevenLabs
            if speak_reply:
                with st.spinner("Generating Jessica's voice..."):
                    audio_bytes = generate_jessica_audio(reply_text)
                    st.audio(audio_bytes, format="audio/mp3", autoplay=True)