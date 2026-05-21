# run_dashboard.py
# Usage: python run_dashboard.py terms.xlsx pps.xlsx postings.xlsx [mapping.xlsx]
import sys
import http.server
import socketserver
import webbrowser
from pathlib import Path

def main():
    if len(sys.argv) < 4:
        print("Usage: python run_dashboard.py <terms.xlsx> <pps.xlsx> <postings.xlsx> [mapping.xlsx]")
        sys.exit(1)
    
    terms, pps, postings = sys.argv[1], sys.argv[2], sys.argv[3]
    mapping = sys.argv[4] if len(sys.argv) > 4 else None
    
    print("Обработка данных...")
    from dashboard_generator import process_data
    process_data(terms, pps, postings, mapping)
    
    PORT = 8765
    Handler = http.server.SimpleHTTPRequestHandler
    Handler.extensions_map.update({'.json': 'application/json'})
    
    print(f"\nЗапущен сервер: http://localhost:{PORT}")
    print("Откройте в браузере: dashboard.html")
    webbrowser.open(f'http://localhost:{PORT}/dashboard.html')
    
    with socketserver.TCPServer(("", PORT), Handler) as httpd:
        httpd.serve_forever()

if __name__ == '__main__':
    main()
