#include <bits/stdc++.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <unistd.h>
#include <thread>
#include <mutex>
#include <cstdio>   // for rename()
using namespace std;



class Node{
    public:
        string key;
        string value;
        Node* frontptr;
        Node* backptr;
    public:
        Node(string data,string val){
            key=data;
            value=val;
            frontptr=NULL;
            backptr=NULL;
        }
};


mutex mtx;
//mutex is just a lock when i call lock_guard mutex myLock(mtx);
//it gets locked and gets unlocked when it comes out of the bracket, thats why use bracket

int max_size;
unordered_map<string, Node*> mpp;
Node* head;     // dummy head and tail for easy accessing
Node* tail;

int N=0;

//declare removeNode before deleteNode
// remove node from its place
void removeNode(Node* node){
    node->frontptr->backptr=node->backptr;
    node->backptr->frontptr=node->frontptr;
}

// delete least used node
void deleteNode(Node* node){
    removeNode(node);
    mpp.erase(node->key);
    delete(node);
} 

//put the recently use node in the front
void placeFront(Node* node){
    head->frontptr->backptr=node;
    node->frontptr=head->frontptr;
    head->frontptr=node;
    node->backptr=head;
}

//initialising required for LRU
void LRUCache(int capacity) {
    head=new Node("","");
    tail=new Node("","");
    head->frontptr=tail;
    tail->backptr=head;
    max_size=capacity;
}


void saveToFile(ofstream &outFile) {
    if (!outFile.is_open()) {
        cout << "error opening file" << endl;
        return;
    }

    Node* node = tail->backptr;

    while (node != head) {
        outFile << "$" << node->key.length() << "\r\n";
        outFile << node->key << "\r\n";

        outFile << "$" << node->value.length() << "\r\n";
        outFile << node->value << "\r\n";

        node = node->backptr;
    }
}

void putInternal(string key, string value) {
    if (mpp.find(key) == mpp.end()) {

        if (mpp.size() == max_size) {
            deleteNode(tail->backptr);
        }

        Node* temp = new Node(key, value);

        mpp.insert({key, temp});
        placeFront(temp);
    }
    else {
        mpp[key]->value = value;

        removeNode(mpp[key]);
        placeFront(mpp[key]);
    }
}

void deleteInternal(string key) {
    if (mpp.find(key) != mpp.end()) {
        deleteNode(mpp[key]);
    }
}

// to save data incase of power cut
void snapshotState() {
    ofstream tempFile("data.txt.tmp");

    if (!tempFile.is_open()) {
        cout << "Error opening temporary snapshot file" << endl;
        return;
    }

    saveToFile(tempFile);
    tempFile.close();

    if (rename("data.txt.tmp", "data.txt") != 0) {
        cout << "Snapshot rename failed" << endl;
        return;
    }

    ofstream clearLog("log.aof", ios::trunc);
    clearLog.close();

    N = 0;
}


void appendLog(string op) {
    ofstream logFile("log.aof", ios::app);

    if (!logFile.is_open()) {
        cout << "Error opening log file" << endl;
        return;
    }

    logFile << op;
    logFile.close();
}

string encodeRESP(vector<string> command) {
    string result;

    result += "*" + to_string(command.size()) + "\r\n";

    for (string &arg : command) {
        result += "$" + to_string(arg.length()) + "\r\n";
        result += arg + "\r\n";
    }

    return result;
}

//so if i use any variable inside the function i defenitely have to declare them before the function


// ofstream is used to write into the file
// create file if doesnt exist, truncate file if exists


string get(string key) {

    if (mpp.find(key) == mpp.end()) {
        return "not found";
    }

    removeNode(mpp[key]);
    placeFront(mpp[key]);

    return mpp[key]->value;
}
    
void put(string key, string value) {

    putInternal(key, value);

    appendLog(
        encodeRESP({"SET", key, value})
    );

    N++;

    if (N >= 50) {
        snapshotState();
    }
}

string DELETE(string key) {

    if (mpp.find(key) == mpp.end()) {
        return "not found";
    }

    deleteInternal(key);

    appendLog(
        encodeRESP({"DELETE", key})
    );

    N++;

    if (N >= 50) {
        snapshotState();
    }

    return "OK";
}

vector<vector<string>> parse(string& buffer) {
    vector<vector<string>> result;

    while (!buffer.empty()) {

        vector<string> command;
        size_t pos = 0;

        if (buffer[pos] != '*') {
            throw runtime_error("Invalid RESP");
        }

        pos++;

        size_t end = buffer.find("\r\n", pos);

        if (end == string::npos) {
            return result; // incomplete
        }

        int count = stoi(buffer.substr(pos, end - pos));
        pos = end + 2;

        for (int i = 0; i < count; i++) {

            if (pos >= buffer.size()) {
                return result; // incomplete
            }

            if (buffer[pos] != '$') {
                throw runtime_error("Expected bulk string");
            }

            pos++;

            end = buffer.find("\r\n", pos);

            if (end == string::npos) {
                return result; // incomplete
            }

            int len = stoi(buffer.substr(pos, end - pos));
            pos = end + 2;

            if (buffer.size() - pos < len + 2) {
                return result; // incomplete
            }

            string value = buffer.substr(pos, len);
            command.push_back(value);

            pos += len;

            if (buffer.substr(pos, 2) != "\r\n") {
                throw runtime_error("Missing CRLF");
            }

            pos += 2;
        }

        result.push_back(command);

        buffer.erase(0, pos);
    }

    return result;
}

void handleClient(int clientSocket) {
    string buffer;
    char temp[1024];

    while (true) {
        int bytesRead = recv(clientSocket, temp, sizeof(temp), 0);

        if (bytesRead <= 0) {
            close(clientSocket);
            return;
        }

        buffer.append(temp, bytesRead);

        vector<vector<string>> commands;
    try {
        commands = parse(buffer);
    } catch (const exception& e) {
        string response = "Error: malformed RESP input\r\n";
        send(clientSocket, response.c_str(), response.length(), 0);
        close(clientSocket);
        return;
    }

        for (auto& vec : commands) {
            if (vec.empty()) continue;

            string function, key, val, response;
            function = vec[0];

            // Don't access vec[1] unless it exists
            if (vec.size() >= 2)
                key = vec[1];

            if (function == "SET") {
                if (vec.size() == 3) {
                    val = vec[2];

                    {
                        lock_guard<mutex> myLock(mtx);
                        put(key, val);
                    }

                    response = "OK";
                }
                else {
                    response = "Error: SET requires a value";
                }

                send(clientSocket, response.c_str(), response.length(), 0);
            }

            else if (function == "GET") {
                if (vec.size() != 2) {
                    response = "Error: GET requires a key";
                }
                else {
                    lock_guard<mutex> myLock(mtx);
                    response = get(key);
                }

                send(clientSocket, response.c_str(), response.length(), 0);
            }

            else if (function == "DELETE") {
                if (vec.size() != 2) {
                    response = "Error: DELETE requires a key";
                }
                else {
                    lock_guard<mutex> myLock(mtx);
                    response = DELETE(key);
                }

                send(clientSocket, response.c_str(), response.length(), 0);
            }

            else if (function == "EXIT") {
                response = "Goodbye";
                send(clientSocket, response.c_str(), response.length(), 0);

                close(clientSocket);
                return;
            }

            else {
                response = "Unknown command";
                send(clientSocket, response.c_str(), response.length(), 0);
            }
        }
    }

    close(clientSocket);
}

bool readBulkString(ifstream &inFile, string &result) {

    string line;

    if (!getline(inFile, line)) {
        return false;
    }

    if (!line.empty() && line.back() == '\r') {
        line.pop_back();
    }

    if (line.empty() || line[0] != '$') {
        return false;
    }

    int len = stoi(line.substr(1));

    result.resize(len);

    inFile.read(&result[0], len);

    if (inFile.gcount() != len) {
        return false;
    }

    // consume \r\n
    char crlf[2];

    inFile.read(crlf, 2);

    if (crlf[0] != '\r' || crlf[1] != '\n') {
        return false;
    }

    return true;
}


void loadFromFile(ifstream &inFile) {

    string key, value;

    while (true) {

        if (!readBulkString(inFile, key)) {
            break;
        }

        if (!readBulkString(inFile, value)) {
            break;
        }

        putInternal(key, value);
    }
}

void replayLog(ifstream &logFile) {
    string buffer(
        (istreambuf_iterator<char>(logFile)),
        istreambuf_iterator<char>()
    );

    vector<vector<string>> commands = parse(buffer);

    for (auto &command : commands) {
        if (command.empty())
            continue;

        if (command[0] == "SET" && command.size() == 3) {
            putInternal(command[1], command[2]);
        }
        else if (command[0] == "DELETE" && command.size() == 2) {
            deleteInternal(command[1]);
        }
    }
}


int main(){
    LRUCache(100);

    // ifstream is used to read from file
    ifstream snapshotFile("data.txt");

    if (snapshotFile.is_open()) {
        loadFromFile(snapshotFile);
        snapshotFile.close();
    }

    ifstream logFile("log.aof");

    if (logFile.is_open()) {
        replayLog(logFile);
        logFile.close();
    }

    int server_fd = socket(AF_INET, SOCK_STREAM, 0);
    if (server_fd < 0) {
        cout << "Socket creation failed\n";
        return 1;
    }
    // AF_INET -> use IPv4 (32 bytes,four decimal numbers rom 0-255 seperated by .)
    // SOCK_STREAM -> guarenteed order of information and lets us know if it failed

    sockaddr_in serverAddress;
    serverAddress.sin_family=AF_INET; // server uses IP4
    serverAddress.sin_port=htons(5000); //Host TO Network Short, It converts your port number into the format expected on the network.
    serverAddress.sin_addr.s_addr = INADDR_ANY; //means accept connections on any network interface. wifi, ethernet. like aims only works on iith vpn 

    if(bind(server_fd,(sockaddr*)&serverAddress,sizeof(serverAddress))<0){
        cout<<"error failed"<<endl;
        return 1;
    };

    if (listen(server_fd, 5) < 0) {
        cout << "Listen failed\n";
        return 1;
    }
    //a client can start connecting (the TCP handshake) before your program calls accept(). 
    //The OS holds those half-finished, not-yet-accepted connections in a queue that's what the 5 controls, how many can be waiting at once before the OS starts rejecting new ones. 
    //accept() is you, at your desk, calling the next person in line.

    sockaddr_in clientAddress; 
    socklen_t clientaddlen=sizeof(clientAddress);

    while(true){
        // When a client connects, the OS writes into that memory itself, filling in the connecting client's actual IP address and port. 
        // That's why you pass a pointer instead of the struct directly accept() needs to modify your variable in place.
        // so you one by one assign sockets to clients and then through threading process them all at a time
        // Assigning = one door, one person let in at a time. Serving = many separate rooms, all occupied and active simultaneously.
        int clientSocket=accept(server_fd, (sockaddr*)&clientAddress,&clientaddlen);
        if (clientSocket < 0) {
            cout << "Accept failed\n";
            break ;
        }
        thread t(handleClient,clientSocket); // clientSocket value copied by thread and passed to handleClient
        t.detach(); // handleClient now runs independantly
    }
    
    

    close(server_fd);
    return 0;
}

