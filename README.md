# StudyForge

StudyForge uses a React/Vite frontend and a Python FastAPI backend. Vite powers local development and the frontend is deployed to Vercel; the Python API and Tesseract OCR run separately (for example, on Render).

## Run locally

Requirements: Node.js 20+ and Python 3.12. Tesseract OCR must be installed for photo processing.

1. In a terminal at the project folder, install frontend dependencies:

   ```powershell
   npm install
   ```

2. Start the Python API in one terminal:

   ```powershell
   py -m pip install -r requirements.txt
   py -m uvicorn main:APP --reload --port 8000
   ```

   If `py` is not available on Windows, use the Python executable directly:

   ```powershell
   & "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m pip install -r requirements.txt
   & "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m uvicorn main:APP --reload --port 8000
   ```

3. In a second terminal at the project folder, run the React app:

   ```powershell
   npm start
   ```

4. Open the Vite URL shown in the terminal (normally `http://localhost:5173`). During development, `/api` requests are proxied to the Python API at `http://127.0.0.1:8000`.

## Deploy

The Vercel deployment hosts the React frontend. The FastAPI/OCR API must be hosted separately because the backend depends on the Tesseract executable. The included `Dockerfile` and `render.yaml` configure a Render API service.

1. Push the project to a GitHub repository. Do not commit `.env`, `.venv`, `node_modules`, or `dist`.
2. Deploy the API on Render using the repository's `render.yaml` Blueprint. Wait for the service to become healthy at `/api/health` and copy its public service URL.
3. Import the same GitHub repository into Vercel. Vercel detects Vite; use `npm run build` as the build command and `dist` as the output directory.
4. In Vercel project settings, add the environment variable `VITE_API_URL` with the Render API URL, for example `https://studyforge-api.onrender.com` (no trailing slash). Redeploy after setting it.
5. Open the Vercel URL and test photo OCR, question generation, and chapter questions.

Render's free service may sleep when idle. The app's 1 GB upload validation is not a guarantee that a free host can accept or process a 1 GB request; use small, compressed photos. Browser microphone input also depends on browser support and microphone permission.
