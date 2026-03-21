from flask import Flask, render_template, request, redirect, flash

app = Flask(__name__)
app.secret_key = "summarizeme-dev-key"

@app.route("/")
def home():
    return redirect("/dashboard")

@app.route("/upload", methods=["GET", "POST"])
def upload():
    if request.method == "POST":
        file = request.files.get("lecture_file")
        title = request.form.get("title", "Untitled Lecture")
        
        if file:
            # TODO: Send to API Gateway → Lambda → S3
            flash(f"'{title}' uploaded! Processing will begin shortly.", "success")
            return redirect("/")
        else:
            flash("Please select a file.", "error")
    
    return render_template("upload.html")

@app.route("/dashboard")
def dashboard():
    # TODO: Replace with actual API Gateway call to get lectures
    lectures = [
        {"job_id": "abc-123", "title": "Intro to Cloud Computing", "status": "COMPLETE", "created_at": "2026-03-01"},
        {"job_id": "def-456", "title": "Data Structures Lecture 5", "status": "TRANSCRIBING", "created_at": "2026-03-02"},
        {"job_id": "ghi-789", "title": "Operating Systems - Processes", "status": "UPLOADED", "created_at": "2026-03-03"},
    ]
    
    return render_template("dashboard.html", lectures=lectures)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)

