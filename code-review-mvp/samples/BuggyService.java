package demo;

import java.security.MessageDigest;
import java.sql.Connection;
import java.sql.Statement;
public class BuggyService {
    private static final String DB_PASSWORD = "P@ssw0rd123";          // D1

    public void cleanup(Connection conn) {
        try {
            conn.close();
        } catch (Exception e) {
        }                                                          // D2
    }

    public void query(Connection conn, String name) throws Exception {
        String sql = "SELECT * FROM users WHERE name = '" + name + "'";  // D3
        conn.createStatement().executeQuery(sql);
    }

    public String md5(String input) throws Exception {
        MessageDigest md = MessageDigest.getInstance("MD5");      // D4
        return new String(md.digest(input.getBytes()), "UTF-8");
    }

    public int avg(int sum, int count) {
        return sum / count;                                       // D5（故意不写规则）
    }

    public void log(String msg) {
        System.out.println("[" + msg + "]");                      // D6
    }

    public void handle(Throwable t) {
        try {
            throw t;
        } catch (Throwable e) {
            e.printStackTrace();                                  // D7
        }
    }
}
