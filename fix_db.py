import sqlite3

db_path = './data/vesta_platform.db'
conn = sqlite3.connect(db_path)
cursor = conn.cursor()

# Update Ved
cursor.execute("UPDATE seniors SET guardian_phone = 'whatsapp:+919148484559' WHERE senior_name = 'Ved'")

# Update Vibhav
cursor.execute("UPDATE seniors SET guardian_phone = 'whatsapp:+919742870636' WHERE senior_name = 'Vibhav'")

conn.commit()
conn.close()
print("Database repaired! Numbers are now in the correct 'whatsapp:+...' format.")
